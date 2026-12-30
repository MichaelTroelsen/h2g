"""Rob Hubbard player-engine detection via opcode-signature matching.

Port of the FindInstruments/FindSubSongs/FindTrackSelector/FindPattern/
FindPlayerVersion blocks in loadfile() (h2g.frm:300-473).

Every game listed in a comment below is a distinct Hubbard player-engine
binary layout; the tool has no idea what game a file is, it just tries each
known byte fingerprint in turn until one matches. Adding support for a new
game/player revision means adding a new signature (and offset) to one of
these chains -- see CLAUDE.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from .search import match_at, search_file
from .sidfile import HLEN, FreqTable, SidFile, find_freq_table

WAVEFORMS = {
    0x00, 0x01, 0x09, 0x11, 0x13, 0x15, 0x17, 0x21, 0x23, 0x25, 0x27,
    0x41, 0x43, 0x45, 0x47, 0x51, 0x53, 0x55, 0x57, 0x81,
    # The four gate-CLEAR forms. Every other entry here sets the gate bit, so
    # a record whose `+2` byte selects a waveform WITHOUT it terminated the
    # instrument table -- `_count_instruments` uses this set as its end test.
    #
    # **Chimera proves these are records rather than terminators, and it is a
    # mid-table proof rather than an argument.** Its `+2` column reads
    # `41 41 41 81 41 41 41 11 [10] 81 11 41 41 41 41 41 41 41 15`: the `$10`
    # sits at index 8 with TEN ordinary waveform records after it, and the
    # widened walk stops on `$0A`, which is not a waveform. So the table is 19
    # records and was being read as 8 -- an eleven-record truncation, not an
    # off-by-one.
    #
    # Scoped by measurement rather than by symmetry: over the corpus these four
    # move exactly three files (Chimera 8 -> 19, Devils_Galop 15 -> 16,
    # Saboteur_II 16 -> 17), and `$20`/`$80` move NOTHING that `$10`/`$40` do
    # not -- checked, so including them costs no blast radius and avoids the
    # near-miss a half-set invites. The combination forms ($12, $22, $52 ...)
    # are deliberately NOT added: no corpus file uses one, so they would be
    # widening on no evidence at all.
    0x10, 0x20, 0x40, 0x80,
}

Logger = Callable[[str], None]


@dataclass
class Detection:
    instr_start: int = -1
    instr_used: int = -1
    track_voices: int = 3
    track_selector: bool = False
    track_hi: int = -1
    track_lo: int = -1
    pattern_hi: int = -1
    pattern_lo: int = -1
    pattern_used: int = -1
    read_track_version: int = 0xFF
    # Upper bound on subtunes taken from the data rather than the PSID header,
    # or 0 when nothing bounds it. The digi engine's orderlist table is capped
    # by the pattern table that follows it.
    subtunes_available: int = 0
    # How many of the header's subtunes are MUSIC, read from the player's own
    # init dispatch, or None where the player has no such dispatch. The rest
    # are the game's sound effects and have nothing in the orderlist table.
    # See find_music_subtunes().
    music_subtunes: Optional[int] = None
    # Version 2 only: the transpose value lives in the byte *after* the command
    # byte rather than in the command byte's own low 7 bits. See detect().
    transpose_operand: bool = False
    # Distance in bytes between consecutive entries of a pointer table. 1 for
    # the separate LO-table/HI-table layout every classic Hubbard player uses;
    # 2 for the "digi" engine, which interleaves lo,hi,lo,hi and doubles the
    # index with ASL before TAY. When it is 2, pattern_hi == pattern_lo + 1.
    table_stride: int = 1
    # Bytes per instrument record: 8 in the classic players, 16 in the digi
    # engine. The fields this converter reads (waveform +2, attack/decay +3,
    # sustain/release +4) sit at the same offsets in both.
    instr_stride: int = 8
    # Which pattern-byte grammar the tune uses -- see patterns.py.
    pattern_dialect: str = "classic"
    # True when the player fetches a SECOND pattern byte after a `>= $80`
    # command operand -- the high byte of a 16-bit pitch-slide step. See
    # _find_slide_operand().
    slide_operand: bool = False
    # True when that second byte is the step's LOW half rather than its high,
    # and the direction is a `CMP #$BF` threshold rather than the operand's
    # bit 0 -- a second slide dialect sharing the same fetch shape. 22 corpus
    # files. See _find_slide_high_first().
    slide_high_first: bool = False
    # Instrument-record offset of the vibrato parameter byte (+5 wherever it
    # is found), or None where the player has no such routine. See
    # _find_vibrato().
    vibrato_offset: Optional[int] = None
    # What the classic loop gates that vibrato on -- a per-note frame counter
    # (a delay) or the note's stored duration (a threshold), read from the
    # player's own compare. None where vibrato_offset is None or no gate was
    # found. See _find_vibrato_gate().
    vibrato_gate: "VibratoGate | None" = None
    # Whether the classic update holds its counter on the bound for two
    # updates, so the oscillation's period is `2 * bound + 1` and not
    # `2 * bound`. See _find_vibrato_dwell().
    vibrato_dwell: bool = False
    # Instrument-record offset of the per-record vibrato DELAY (record +14 in
    # the six `$1003` files): frames the oscillator is silent after the note
    # fetch, on top of the age gate. None elsewhere. See
    # _find_vibrato_delay_offset().
    vibrato_delay_offset: Optional[int] = None
    # 1 where the depth loop tests its count last, so the record's shift field
    # shifts `shift + 1` times; 0 where it shifts `shift` times. See
    # _find_vibrato_shift_extra().
    vibrato_shift_extra: int = 0
    # The OTHER vibrato: an LFO table walked one entry per frame, which is the
    # command-table engine's form and shares no byte format with the above.
    # Mutually exclusive with vibrato_offset -- see _find_table_vibrato().
    table_vibrato: "TableVibrato | None" = None
    # And a THIRD vibrato: one routine assembled into 25 corpus files, whose
    # oscillator is a global triangle rather than anything per instrument, and
    # whose record byte is a bare right-shift count rather than the $78/$07
    # pair. Mutually exclusive with both of the above -- see
    # _find_triangle_vibrato().
    triangle_vibrato: Optional[int] = None
    # The note-length threshold that player gates the vibrato on, read from
    # its own CMP -- _find_triangle_gate().
    triangle_gate: Optional[int] = None
    # Whether the player kills the envelope when a note ends, so the record's
    # release nibble is never audible -- find_envelope_cut().
    envelope_cut: bool = False
    # Whether this player parks silence in a voice's stored waveform until the
    # voice's first instrument is named, so a note reaching the SID before then
    # sounds nothing -- find_pre_instrument_silence().
    pre_instrument_silence: bool = False
    # Whether the note-end gate-off sits behind `LDA counter,X / BNE` on the
    # hold path of a `DEC counter,X / BMI fetch` sequencer, so a zero-`wait`
    # event never reaches it and ties into the next note -- find_gate_hold().
    gate_hold: bool = False
    # Whether the player tests effect bit $40 -- a fixed pitch for the attack,
    # taken from its own note table. _find_effect_bit40().
    effect_bit40: bool = False
    # File offset of the per-instrument NOTE-INDEX array bit $40's handler
    # reads its fixed pitch from (`LDA idx,Y` in its own body), indexed by
    # i * instr_stride like the records; -1 where the handler was not read.
    # Distinct from `wave_program`: the two name the same cell in 26 corpus
    # files and a different one in After_8 (handler +12, wave_program +8),
    # and this is the one the player sounds. Powerplay Hockey was a second
    # disagreement only while `find_wave_program` was file-wide and named
    # the other engine's array; scoped to the selected engine the two agree
    # there too (`_wave_program_fetch_site`). _find_fixed_pitch_index().
    fixed_pitch_index: int = -1
    # Effect bit $10's arpeggio: a three-step semitone sequence stepped by a
    # *global* phase counter. _find_pitch_seq().
    pitch_seq: Optional["PitchSeq"] = None
    # True when the player's instrument effect byte (+7) really is Warhawk's
    # bit-field, proved by finding the routine that tests it. The byte is NOT
    # a shared format across the player family -- see _find_effect_routines().
    effect_rise: bool = False   # bit $02: +1 semitone every 4 frames
    # Bit $02 as the rise's mirror, Las_Vegas_Video_Poker $537B: the same
    # block with `DEC note,X` repeated, so the voice's note index FALLS a few
    # semitones every few counter steps -- see _find_effect_fall(). Consulted
    # only where the rise matched nothing; emitted by goatwriter.rise_stair.
    effect_fall: Optional["EffectFall"] = None
    # 0-based records that set the rise and no arpeggio whose wavetable program
    # `_wavetable_entries` wrote WITHOUT the glide because the pattern side
    # spells their climb as ties (`rise_stair.rise_only_stair_records`). It is
    # filled while the wavetable is laid out and read by `rise_stair_plan`,
    # so a record is never left with neither.
    rise_tie_records: set = field(default_factory=set)
    # Bit $02's OTHER reading, Hubbard's own "skydive" (Hunter_Patrol
    # $A2C9): a fall of the frequency HIGH byte, one step every other
    # frame, in the last ticks of a long note. Consulted only where the
    # rise above was not found -- see _find_skydive().
    skydive: Optional["Skydive"] = None
    # The same block with no ticks-left window (Game_Killer $0B33): the
    # high byte steps on every other tick of the WHOLE note, up (`INC`) or
    # down (`DEC`). Consulted only where neither reading above matched --
    # see _find_note_rise().
    note_rise: Optional["NoteRise"] = None
    # Bit $02 as the frequency HIGH byte rising $01 on every frame the
    # effects run -- see _find_frame_rise().
    frame_rise: bool = False
    # ... and falling $01 a frame to zero, the same block with its `INC`
    # written over by `DEC` (Devils_Galop) -- see goatwriter/frame_fall.py.
    frame_fall: bool = False
    # Bit $02 read a FOURTH way, Rasputin $C35A: the voice's stored waveform
    # EORed with a mask on a free-running per-voice counter -- see
    # _find_wave_eor(). Emitted with a per-note phase split
    # (goatwriter.wave_eor; the A/B is at WAVE_EOR_SHAPE). Consulted only
    # where no other bit-$02 reading matched.
    wave_eor: Optional["WaveEor"] = None
    # Bit $02 read a FIFTH way, Mega_Apocalypse $4DBF: the skydive's falling
    # high byte, started by a per-record frame count on a per-voice counter
    # that the note's fetch resets, with no stop at zero -- see
    # _find_counter_fall(). Consulted only where no other reading matched.
    counter_fall: Optional["CounterFall"] = None
    effect_arp: bool = False    # bit $04: alternate with note - (byte >> 4)
    # Semitones *up* for the second arpeggio dialect, whose interval is
    # hardcoded in the routine rather than taken from the record's high
    # nibble. 0 means the nibble form above. See _find_effect_routines.
    arp_fixed_up: int = 0
    # The nibble form's per-record half-period code (`nibble_arp_period`):
    # an octave record divides the counter by `#$02` or `#$04`, every other
    # record by `#$01`. None where the block has no such code (Mozart), for
    # the fixed form, and where there is no nibble block.
    arp_nibble_period: Optional["NibbleArpPeriod"] = None
    effect_drum: bool = False   # bit $01: pitch sweep down, then noise
    # Bit $01 in Tarzan's dialect (`DRUM_FALL16_SHAPE`): from the note's
    # second tick the 16-bit frequency falls by this many units a frame and
    # the gate is masked off. 0 where the block is absent. Consulted only
    # where `effect_drum` matched nothing.
    drum_fall_step: int = 0
    # Bit $01 in Chicken Song's dialect (`STORED_WAVE_FALL_SHAPE`): from call
    # `first_call` of a note the voice's frequency HIGH byte falls one a call
    # (`$0100`) with the stored waveform kept. None where the block is
    # absent. Consulted only where `effect_drum` and `drum_fall_step` matched
    # nothing.
    stored_wave_fall: Optional["StoredWaveFall"] = None
    # Instrument-record offset of the byte that enables the player's per-call
    # re-assert of $D400/$D401 from its own note table, or None where the
    # player has no such block. **This is what decides whether a bit-$01 drum
    # ends back on the note's pitch or parked at the bottom of its sweep**, and
    # it is a fact about the RECORD, not about the file -- Last V8's record 0
    # returns while its records 9 and 10, in the same player, do not. See
    # _find_note_reassert() and drum_returns_to_base().
    note_reassert_offset: Optional[int] = None
    effect_pulse_lo: bool = False  # bit $08: accumulate +6 into pulse width LO
    # A SECOND, mutually exclusive reading of the same byte -- see
    # _find_two_stage(). In this family bit $04 is not an arpeggio at all: it
    # holds an attack waveform for a per-instrument number of frames and then
    # drops to the record's own +2. Both file offsets are indexed by the same
    # i * instr_stride the effect byte itself is.
    effect_two_stage: bool = False
    # Set from the player's own orderlist reader; see _find_track_terminators.
    track_fd_ends: bool = False
    # `$FD nn` is a two-byte TRANSPOSE command that continues the orderlist,
    # not a terminator. Six files carry it (Go_Go_Dash, Lion_Heart,
    # Pacific_Coast, Radio_ACE, Sun_Never_Shines, Lakers_vs_Celtics); their
    # reader ends on `$FF` and stores the operand into a per-voice cell that
    # is added to a note index and bounds-checked against `#$60` -- the
    # frequency table's own length. Read from each player's reader, never
    # assumed from the version, for the reason `track_fd_ends` records.
    track_fd_transpose: bool = False
    # `$FD a b` is a THREE-byte tempo command that continues the orderlist
    # (Knucklebusters `$04B0`): `a` goes to the speed gate's reload and
    # counter, `b` to the outer gate's. -1 when absent, otherwise the CPU
    # address of the cell `a` is stored to, which `_orderlist_tempo_terms`
    # checks against the speed gate it read. See _find_fd_tempo.
    track_fd_tempo: int = -1
    track_fe_command: bool = False
    # ...and the `$FE nn` operand is stored into the outer gate's COUNTER as
    # well as its reload, so every tempo change restarts the gate's cycle
    # (R working calls, then the skip) instead of letting the old cycle run
    # out. See _find_fe_gate_restart and goatwriter.restarted_gate_calls.
    track_fe_restarts_gate: bool = False
    # File offset of a static PER-INSTRUMENT note-transpose table, or -1.
    # One corpus file has it (Food_Feud, $956D, 14 bytes: +12 on records 11
    # and 12, 0 elsewhere). The player reads it at every instrument change
    # with X = the pattern's instrument operand and stores the byte in a
    # per-voice cell that is ADDED TO EVERY NOTE before the frequency lookup
    # -- so it is a sticky per-voice transpose keyed on the instrument in
    # force, applied at the note, and the voice's orderlist carries nothing
    # for it (Food Feud's voice-0 orderlist has no byte >= $80 at all). See
    # INSTR_TRANSPOSE_SHAPE and patterns._build_raw_pattern's `instr_transpose`.
    instr_transpose: int = -1
    # ...and, for each pattern that sounds a note BEFORE naming an
    # instrument, the cell's value when the orderlists reach it -- carried in
    # from the previous pattern on that voice. Empty unless `instr_transpose`
    # is set; filled by tracks.instrument_transposes at the end of
    # convert_tracks, because it needs the orderlists in play order and
    # patterns.decode_entry -- every reader of a pattern -- needs the answer.
    # A pattern absent from the map starts at 0.
    instr_entry_transposes: Dict[int, int] = field(default_factory=dict)
    # The records after which a bit-6 rest does NOT park `$08` under
    # `--rest-wave-silence` (`rest_wave_rewrite_records`), and, for each
    # pattern with a bit-6 rest before its first instrument byte, the record
    # standing when the orderlists reach it. Both are set by `convert` only
    # when the option is on and the player has such records, and are empty
    # otherwise -- which is what keeps every other conversion byte-identical.
    rest_wave_exempt: frozenset = frozenset()
    # Records the interleaved `$FD nn` players do not add the orderlist
    # transpose to (flag byte bit 0; see transpose_exempt.py). Set by
    # `convert`, empty on every other file.
    transpose_exempt: frozenset = frozenset()
    rest_entry_records: Dict[int, int] = field(default_factory=dict)
    # `convert(drum_gate_off=...)`, carried here so the wavetable emitter can
    # read it without threading a parameter through every layout call.
    # False by default, which keeps every conversion byte-identical.
    drum_gate_off: bool = False
    # `convert(drum_sustain_gate_off=...)`, the same carriage: a sustaining
    # drum record keeps the drum shape (gate-off and fall). False by default.
    drum_sustain_gate_off: bool = False
    # `convert(drum_alt_fall=...)`, the same carriage: a bit-$01 drum record
    # that also alternates its waveform (bit $02) carries the drum's
    # high-byte fall inside the alternation program. False by default.
    drum_alt_fall: bool = False
    # `convert(drum_alt_sweep=...)`: the same fall with no wavetable headroom
    # held back, taken only where the plain table has room (W_A_R_Preview).
    drum_alt_sweep: bool = False
    # `convert(arp_gate_lattice=...)`: the wavetable's steps on
    # the outer gate's passing calls (`goatwriter.gate_lattice`).
    arp_gate_lattice: bool = False
    # The drum block spells its decrement `DEC shadow,X` straight after the
    # duration compare (`DRUM_SHADOW_DEC_SHAPE`, Lightforce `$F3E5`), so the
    # FIRST sweeping frame already reaches the chip. Warhawk's spelling stores
    # the value it loaded and decrements after. Set by `_find_drum_shadow_dec`
    # where `effect_drum` matched, False elsewhere.
    drum_shadow_dec: bool = False
    # `convert(drum_split_tick=...)`, the same carriage, now INERT: the split
    # tick is unconditional (`ticked_nibble_arp_entries`). Nothing reads it.
    drum_split_tick: bool = False
    # Interleaved records whose every note starts on a `$87 nn mm`, when
    # `convert(ilv_start_cutoff=...)` is on (`goatwriter.filters.
    # ilv_start_cutoff_command_records`): their filter table leaves the
    # cutoff row out and each note's own row carries `CMD_SETFILTERCUTOFF`.
    # Empty by default, which keeps every conversion byte-identical.
    ilv_cutoff_cmd: frozenset = frozenset()
    # `{Goattracker instrument: frames its drum notes hold the gate}` for the
    # records the bit-$02 alternation emitter writes under `drum_gate_off`
    # (`goatwriter.drum_unit.drum_first_units`), set by `convert` just before
    # the build. Empty by default and for every player without an outer gate,
    # which keeps those conversions byte-identical.
    drum_first_unit: Dict[int, int] = field(default_factory=dict)
    two_stage_wave: int = -1    # file offset of the attack-waveform table
    two_stage_frames: int = -1  # file offset of its duration table
    # Bit $02 in the SAME family, and not the rise: the voice's waveform
    # alternates every frame between the record's own +2 and a second table,
    # picked by a per-voice frame counter's low bit (W_A_R $E759). File offset
    # of that table's first entry, indexed by the same i * instr_stride.
    wave_alternate: int = -1
    # A second dialect of the same alternation (Hollywood or Bust $0774,
    # Chicken Song): the alternate is not tabled but *derived* from the
    # voice's own waveform as `$80 | (wave & $07)` -- noise keeping the
    # control bits -- and the counter is global rather than per voice. True
    # where that block was found; `wave_alternate` stays -1 for it.
    wave_alternate_noise: bool = False
    # The derived dialect's nibble arpeggio, where it directly follows the
    # alternation and tests the SAME global counter with `AND mask / BNE
    # note` (WAVE_ALT_ARP_SHAPE): then a record whose mask is $01 sounds
    # the note minus its nibble on exactly the frames the alternation gives
    # the record's own waveform, and the note on its noise frames.
    wave_alternate_arp: bool = False
    # A THIRD reading of bit $02, Ninja $CAFD: a two-stage attack whose
    # waveform and duration are per *voice* rather than per instrument -- two
    # static three-byte tables the player indexes by the voice it is
    # servicing. File offsets of those tables, or -1 -- see
    # _find_voice_two_stage().
    voice_two_stage_alt: int = -1
    voice_two_stage_frames: int = -1
    # Bit $01 in the same player, and the per-voice spelling of
    # `wave_alternate`: the voice's waveform alternates every call between the
    # record's own +2 and a three-byte table indexed by voice rather than by
    # instrument. File offset of that table, or -1 -- see
    # _find_voice_wave_alternate().
    voice_wave_alternate: int = -1
    # Bit $04 in the same player, and the per-voice spelling of an arpeggio:
    # the note alternates with `note + interval` wherever a per-note frame
    # counter AND a per-voice mask is nonzero, interval and mask both from
    # three-byte tables indexed by voice. File offsets of the two tables, or
    # -1 -- see _find_voice_arp().
    voice_arp_interval: int = -1
    voice_arp_mask: int = -1
    # Bit $08 on the SAME counter as `wave_alternate`, and the *note* rather
    # than the waveform: the voice's pitch alternates every frame between the
    # played note and a fixed note number held in a parallel per-instrument
    # array (Flash Gordon $139A). File offset of that array's first entry,
    # indexed by the same i * instr_stride -- see _find_note_alternate().
    note_alternate: int = -1
    # The per-frame pulse-width sweep -- see _find_pulse_sweep(). Both are set
    # together or neither is. `pulse_bounds` is the file offset of an array
    # indexed by the same i * instr_stride the records are, holding the two
    # nibbles the sweep turns around at; `pulse_rate_field` is the byte offset
    # within a record that holds the per-frame step.
    pulse_bounds: int = -1
    pulse_rate_field: int = -1
    # How the bounds engine's note-start code gates the reseed of $D402/$D403
    # from the instrument record -- see _find_pulse_reseed_gate(). Only
    # meaningful when pulse_bounds >= 0. "lda_bmi": the note byte itself is
    # tested (`LDA note / BMI skip`, absolute or zero-page addressing) before
    # the unconditional store, in 28 of 42 corpus bounds-engine files
    # (Saboteur_II $F162, where the reseed rule below is validated against a
    # siddump trace: 1314/1314 attack onsets). "other": the store is
    # unconditional in this walk's own window but a *different* cell gates
    # reaching it at all (13 files, e.g. After_8 $11A4 `LDA $1684 / BNE
    # $11E4` -- validated the same way: 713/713 attack onsets on a 180 s
    # trace). "" when neither shape is found (1 file, IK_plus, which writes
    # $D402/$D403 some other way not yet characterised) -- a walk that
    # depends on the reseed rule must not assume it holds there.
    pulse_reseed_gate: str = ""
    # The *other* pulse engine, selected by effect bit $08 and mutually
    # exclusive with the sweep above: 34 corpus files sweep, 21 accumulate,
    # none do both. (23 accumulate counting the zero-page dialect,
    # PULSE_LO_SHAPES -- Samantha Fox and Spellbound, read since 2026-10-04.) `pulse_lo_base` is the file offset of a second
    # per-instrument record array, strided like the instrument table, whose
    # +0/+1 seed the 12-bit width at note start and whose +6 is added to the
    # low byte every frame. -1 when the block is absent or unreadable.
    pulse_lo_base: int = -1
    # The accumulate block's `ORA #imm` (PULSE_LO_ORA_SHAPES): the record keeps
    # `(lo + rate) | fold`. 0 in the plain spellings.
    pulse_lo_fold: int = 0
    # The record offset whose ZERO value sends the player straight from the
    # note's instrument-record reads to the accumulate block with the carry
    # CLEAR (`_pulse_lo_skip_field`): Master_of_Magic `$C182`-`$C19B`, the
    # `ASL / ASL / ASL / TAY` of the instrument number leaves C = 0 and the
    # `LDA rec+5,Y / STA / BEQ` skips the vibrato block that would set it.
    # So `ADC rate` adds exactly the rate for such a record. -1 where the
    # shape is not read (and for the folded spellings).
    pulse_lo_skip_field: int = -1
    # The vibrato block's CARRY, for a record whose skip field is NOT zero
    # (`_pulse_lo_vib_carry`): (frame counter's image byte, its fold mask,
    # the fold's half, the duration threshold, the three voices' note-byte
    # images), or () where the shape is not read. `ADC rate` then adds
    # `rate + 1` on a frame where the folded counter is 0 and the voice's
    # note byte `& $1F` reaches the threshold (Hunter_Patrol `$A154`-`$A1A2`).
    pulse_lo_carry: tuple = ()
    # The fourth engine (PULSE_PROG_SHAPE): file offset of the program
    # pointer table's low bytes (the high bytes follow, `pulse_prog_count`
    # later), and how many programs there are; -1 / 0 when absent.
    pulse_prog_table: int = -1
    pulse_prog_count: int = 0
    # The third pulse engine -- see _find_pulse_tri(). A triangle across the
    # 12-bit width like `pulse_bounds`, but its turnaround nibbles are constants
    # in the routine rather than a per-record array, and its rate byte packs
    # two fields: & $E0 the step, & $1F the frames between steps. The high
    # nibbles are read from the two CMP operands, never assumed. `gated` is
    # whether the routine sits behind an effect-bit-$08 test, which decides
    # whether it or the accumulate engine above runs for a given record; five
    # of the 24 corpus files carrying it have no such test and sweep every
    # record. The rate is at record +6 in 24 of 24, the same byte the
    # accumulate engine uses.
    pulse_tri_lo: int = -1
    pulse_tri_hi: int = -1
    pulse_tri_gated: bool = False
    # The triangle's MASK DIALECT, read from the routine's two AND operands:
    # step = rate & step_mask, frames between steps = (rate & delay_mask) + 1.
    # $E0 / $1F in the absolute-address dialect (PULSE_TRI_SHAPE, Commando,
    # where the signature fixes them); $F0 / $0F in the zero-page per-voice
    # one (PULSE_TRI_ZP_SHAPE, Samantha Fox and Spellbound, where they are
    # read off the routine). `per_voice` is that second dialect's other half:
    # its accumulator is a per-voice zero-page pair RESEEDED from record
    # +0/+1 at every note fetch, so it does not free-run and a Goattracker
    # pulse program restarting with the note models it exactly.
    pulse_tri_step_mask: int = 0xE0
    pulse_tri_delay_mask: int = 0x1F
    pulse_tri_per_voice: bool = False
    # `(rate & step_mask) >> step_shift` is the step: 1 in the command-table
    # engine's spelling (PULSE_TRI_CMD_SHAPE's `AND #$F0 / LSR`), else 0.
    pulse_tri_step_shift: int = 0
    # The command-table engine's NOTE FETCH zeroes the sweep's delay counter
    # and falls through into the sweep in the same call, so a note's first
    # width is the seed PLUS one step (`_pulse_tri_cmd_first_step`).
    pulse_tri_first_step: bool = False
    # The command-table engine's turnaround cells are PER VOICE
    # (PULSE_TRI_CMD_SHAPE): `((lo, hi), ...)` for voices 0..2 where they
    # disagree (Chicken_Song), else `()`. `pulse_tri_lo/hi` then hold the
    # bounds most voices share, and `pulse_tri_record_bounds` -- filled by
    # `goatwriter.build_sng` from the finished patterns, which know which
    # voice sounds which record -- overrides them per record.
    pulse_tri_voice_bounds: Tuple[Tuple[int, int], ...] = ()
    pulse_tri_record_bounds: Dict[int, Tuple[int, int]] = field(
        default_factory=dict)
    # Effect byte bit $80, in the eight-flag format only -- and it is not one
    # block. The 12 corpus files that test it split three ways; see
    # _find_effect_bit80(). "sfx" (9 files) is the *game's* sound effect, keyed
    # off a global state cell no converted tune ever writes; "program" (2) is a
    # per-instrument byte-code wave program; "pitch" (1) steps the frequency
    # from a duration/delta table. Read only -- goatwriter consumes none of it,
    # for the reasons in H2G-CONVERSION-METHOD.md section 7.jj.
    effect_bit80: str = ""
    # The "sfx" shape's own numbers -- see _find_sfx_drum(). It is a
    # fixed-pitch noise burst on one voice, fired every `sfx_period` frames
    # while an instrument with bit $80 is playing: frequency HIGH byte
    # `sfx_pitch` (never the note's), waveform $81, and a cutoff and volume
    # the block also writes. -1 when the block is absent.
    sfx_pitch: int = -1
    sfx_voice: int = -1
    sfx_period: int = -1
    # File offset of the "program" shape's per-instrument pointer array (two
    # bytes per record, strided like the instrument table), or -1.
    effect_program: int = -1
    # The byte-code wave program -- see find_wave_program(). Found in 29 of the
    # 95 corpus files, which makes it the most widespread instrument mechanism
    # still unemitted. `wave_program` is the file offset of the per-instrument
    # pointer array; `wave_program_gate` is the effect-byte bit that selects it,
    # 0 where the shape was not recognised. Read only -- goatwriter consumes
    # neither yet.
    wave_program: int = -1
    wave_program_gate: int = 0
    # Classic dialect only: bit 7 of a pattern note byte is a flag, not part of
    # the note -- the player masks it off before the frequency lookup.
    note_flag: bool = False
    # True when the player tests bit 6 of the status byte FIRST and alone
    # (`BIT status / BVS`), branching past the operand read AND the note read
    # -- so a $C0-$FE status byte consumes only itself. See STATUS_BIT6_SHAPE.
    status_bit6: bool = False
    # True when the fetch tests `status & $60 == $60` BEFORE the bit-6 test
    # (`AND #$60 / CMP #$60 / BNE / JMP <advance>`): such an event is a pure
    # duration extension -- it reloads the counter, leaves the voice's wave,
    # note and gate alone, and (bit 5 set) never closes the gate at its end.
    # Only Delta carries the shape in the corpus. See STATUS_CONTINUE_SHAPE.
    status_continue: bool = False
    # ...and whether the branch it takes silences the voice *itself* rather
    # than leaving it to the ordinary end-of-note path. 21 of the 61 files
    # with the shape do. Read and logged; **not** a gate on anything, because
    # the voice ends up released across the rest either way -- see
    # _find_rest_silences, which explains why gating `--rest-keyoff` on it
    # was wrong.
    rest_silences: bool = False
    # ...and *how*, for the one caller that needs the distinction. Only the
    # testbit family parks `$08` in the voice's stored waveform, which is the
    # thing `--rest-wave-silence` reproduces; the envelope-zeroing family
    # (Ricochet, 4 files) writes no waveform at all and a KEYOFF already says
    # what it does. "" where no rest silences.
    rest_silence_kind: str = ""
    # Whether that same branch zeroes the voice's **envelope pair**, which is
    # the half of the routine both families share -- see
    # _find_rest_silence_envelope. True on all 21 files `rest_silences` is
    # true of, and on no other.
    rest_silence_envelope: bool = False
    # "cmdtable" dialect only (see _detect_cmdtable): file offset of the
    # note-duration lookup table, how many operand bytes each $8x command
    # takes, and which command index sets the instrument.
    duration_table: int = -1
    cmd_operands: tuple = ()
    cmd_instrument: int = -1
    # The per-voice instrument-index cell the note fetch reads (the
    # CMDTABLE_INSTR_CELL `LDA cell,X`), as a C64 address; -1 elsewhere. Its
    # image bytes are the record each voice holds before a pattern names one
    # (goatwriter.lfo_wave's walk reads them).
    cmd_instr_cell: int = -1
    # "cmdtable" dialect: which $8x command is the pitch slide, and the mask
    # its handler applies to the second operand to get the step's high half.
    # -1 when the shape is absent. See _cmdtable_slide().
    cmd_slide: int = -1
    cmd_slide_mask: int = 0
    # "cmdtable" dialect: which $8x command writes the per-voice transpose
    # cell the note fetch adds (`AND #$7F / CLC / ADC cell,X`), or -1. When
    # it is found the track-read version becomes 11 -- version 0's reader
    # with that command lifted into the orderlist. See _cmdtable_transpose().
    cmd_transpose: int = -1
    # "cmdtable" dialect: the chord arpeggio's per-note reading,
    # {pattern: {event ordinal: (offsets on frames 0-2, voice, record held,
    # intro wave, intro frames)}} -- filled by convert() from cmd_chord.chord_note_cycles
    # (it needs the orderlists), empty everywhere else.
    cmd_chord_notes: Dict[int, Dict[int, tuple]] = field(default_factory=dict)
    # {(track, frame): semitones} -- the plays of those notes whose chord is off
    # (cmd_chord.chord_note_cycles' `bare`), read by goatwriter.call_pitch.
    cmd_chord_bare: Dict[Tuple[int, int], int] = field(default_factory=dict)
    # {Goattracker instrument: LFO walk index} of the records whose
    # LFO-table vibrato is a wave program (`convert(lfo_wave=)`), set by
    # goatwriter.build_sng on every build -- empty everywhere else.
    lfo_wave_phases: Dict[int, int] = field(default_factory=dict)
    # {record index: our calls per original tick / multiplier} for a player
    # whose outer gate reloads from the track (`track_fe_command`), set by
    # `build_sng` from `pulse.track_set_tick_ratios` before any wavetable is
    # laid out; empty everywhere else. The bit-$01 drum block steps once per
    # TICK, so its sweep is sized on this clock (`wavetable._drum_entries`).
    drum_tick_ratios: Dict[int, object] = field(default_factory=dict)
    # {Goattracker instrument: the global counter's parity on its attack
    # frame} where `wave_alternate_arp` holds (`derived_arp_parities`), set
    # by goatwriter.build_sng on every build -- empty everywhere else.
    derived_arp_parity: Dict[int, int] = field(default_factory=dict)
    # {Goattracker instrument: the global counter's residue (mod the block's
    # cycle, 8 at an octave's mask $04) on the majority of its attacks} for
    # the same dialect (`derived_arp_residues`), set beside the parity.
    derived_arp_residue: Dict[int, int] = field(default_factory=dict)
    # Player calls one emitted row is meant to last. 1 everywhere except the
    # "cmdtable" dialect, whose durations come from a table of multiples --
    # see patterns.cmdtable_frames_per_row, which fills this in.
    frames_per_row: int = 1
    # The instrument each voice plays before any pattern selects one. The
    # player keeps a per-voice instrument index in a three-byte array and only
    # writes it when a pattern carries an instrument byte, so the array's
    # image value is what a voice sounds until then. Empty when the shape that
    # names it (INSTRUMENT_INDEX_SHAPE) is not present. See
    # tracks.apply_initial_instruments.
    initial_instruments: Tuple[int, ...] = ()
    # The instrument index the player's INIT writes into all three voices'
    # slots (`LDA #imm / STA array,X / DEX / BPL`), or None where its init
    # writes none (the image value above is then the only reading there is).
    # Unlike the image, this is what the tune starts every voice on, in 108
    # of the 166 subtunes of the 36 players that carry it (a siddump of
    # frame 0 finds the file image instead in 26: see
    # `note_passes._track_start`). See `_find_init_instrument`.
    init_instrument: Optional[int] = None
    # The instrument a voice holds before any pattern names one, for a player
    # whose per-voice index lives in ZERO PAGE and whose init never writes it
    # (Samantha_Fox_Strip_Poker: `LDA $B3,X`, written only by the pattern
    # reader), so every subtune of a fresh machine starts every voice on
    # record 0. None everywhere else. See `_find_zp_start_instrument`.
    zp_start_instrument: Optional[int] = None
    # The per-instrument filter array, once located. None in the 71 corpus
    # files whose player either has no filter routine or whose sweep origin
    # cannot be read statically -- see find_filter().
    filter: "FilterInfo | None" = None
    # The INTERLEAVED dialect's filter, which the classic `FILTER_SHAPE`
    # cannot reach -- a stride-8 table indexed by a program number held in
    # the instrument record, rather than an array indexed by the instrument.
    # Read only where `filter` came back None, and the two are disjoint over
    # the corpus: 6 files here, 0 of them with a classic filter.
    ilv_filter: "IlvFilterInfo | None" = None
    # The $D418 low nibble the play routine's entry writes from an
    # immediate (`FILTER_MODE_ENTRY_SHAPE`), when it is below $F; None when the
    # shape is absent or the level is $F (GoatTracker's own default).
    # `find_master_volume`. Consulted by `master_volume` only.
    master_volume: Optional[int] = None
    # (base, voice): the play routine derives the $D418 volume from a voice's
    # orderlist POSITION, `LDA #base / SEC / SBC pos / CMP #$0F / BCS / ORA #$10
    # / STA $D418`, so volume = base - position for the fifteen positions
    # base-14..base (a fade to silence). `voice` is `pos`'s index into the
    # position array the orderlist reader increments. `find_master_fade`.
    # Consulted by `master_fade` only.
    master_fade: Optional[Tuple[int, int]] = None
    # True when the volume write sits inside the row fetch (the second
    # spelling, `MASTER_FADE_SHAPE_FETCH`): it runs only on a row carrying an
    # instrument byte, so a position whose rows carry none never writes.
    master_fade_fetch: bool = False
    # True when the tune's END routine writes `$D418` = 0 (`LDA #0; STA flag;
    # STA $D418; CLI`, Confuzion `$08B9`, reached when the track reader meets
    # the end of the orderlists): the original goes silent by that write, not
    # by any note. `TUNE_END_VOLUME_SHAPE`. Consulted by `master_fade` only.
    tune_end_volume: bool = False
    # True when the player carries the stop-state zeroing block (`LDA #0 /
    # LDX n / LDY voice,X / STA $D404,Y / DEX / BPL`, Kings of the Beach
    # ingame `$90AD`): a stop request (the `$FE` pattern byte's `JSR` to the
    # stop entry) makes the NEXT play call write waveform `$00` on every voice
    # at once and then freeze. `STOP_ZEROES_CTRL_SHAPE`. Consulted by
    # `master_fade.park_end_wave` only.
    stop_zeroes_ctrl: bool = False
    # (offset, length) of every signature the main detection chains matched.
    # Each is a run of bytes *known* to be the player's own code -- that is
    # what the signature fingerprints -- so anything else claiming those bytes
    # (a pattern-table entry, say) is provably not pointing at pattern data.
    # Read by tracks.track_table_extent (and by patterns.phantom_patterns
    # until --reject-phantoms was removed at v0.5.511).
    code_spans: List[Tuple[int, int]] = field(default_factory=list)
    # The player's note frequency table, once located, and the semitone
    # offset a pattern's note byte needs to name the same pitch in
    # Goattracker. 0 for 88 of the 95 corpus files; -1 for the one whose
    # table has an unused $0000 at entry 0 (Skate or Die intro), which
    # without this plays a semitone sharp from end to end. See
    # sidfile.find_freq_table -- the *tuning* half of the same measurement
    # is deliberately not applied here, only reported.
    freq_table: Optional[FreqTable] = None
    note_base: int = 0
    # A multi-player file's players, one per play routine the init/play
    # dispatch names, each with the tables read from its own code range.
    # Empty for every single-player file. Read, not converted: the fields
    # above still describe the first player, exactly as before. See
    # `find_players`.
    players: Tuple["PlayerTables", ...] = ()
    # The note rows that sound an entry 93-95 of the player's table, which
    # Goattracker's note column (92 at most) cannot name: {a slice's note
    # column: its rows, or None where unknown}. Filled by `convert_patterns`
    # and read by `past_table_wave`, which plays them from the wavetable. A
    # result of the conversion, not a property of the file.
    top_cols: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def can_convert(self) -> bool:
        return (self.track_lo > 0 and self.track_hi > 0
                and self.pattern_lo > 0 and self.pattern_hi > 0)

    def tri_bounds(self, i: int) -> Tuple[int, int]:
        """(low nibble, high nibble) the triangle of record `i` turns at: the
        record's own pair where `set_tri_record_bounds` set one, else the
        engine's (`pulse_tri_lo`, `pulse_tri_hi`)."""
        return self.pulse_tri_record_bounds.get(
            i, (self.pulse_tri_lo, self.pulse_tri_hi))

    def set_tri_record_bounds(self, tracks: List[List[int]],
                              patterns: List[List[int]], lead: int,
                              first_note: int, last_note: int) -> None:
        """Fill `pulse_tri_record_bounds` from the finished patterns, or
        clear it. Called by `goatwriter.pulse.track_set_tick_ratios`, the one
        place `build_sng` hands the patterns over before any record's pulse
        program is laid out; `first_note` / `last_note` are the Goattracker
        note range (`goatwriter.constants`, which this module cannot import).

        The command-table engine's turnaround cells are per VOICE
        (`pulse_tri_voice_bounds`; Chicken_Song: voices 1 and 2 turn between
        nibbles 8 and F, voice 3 between 1 and 4) and a Goattracker pulse
        program is per RECORD, so each record turns where the voice that
        mostly sounds it does. A record sounded on one voice takes that
        voice's pair; one sounded on several takes the pair of the voice with
        most of its note rows (the lowest voice on a tie) -- wrong on the
        others, right where it is mostly heard. Only a record whose pair
        differs from the engine's global one is entered, so a uniform file
        sets nothing. Voices are `track index % 3` over every subtune, and a
        record is `current instrument - lead - 1` (`pulse_usage`'s walk)."""
        self.pulse_tri_record_bounds = {}
        if not self.pulse_tri_voice_bounds or self.pulse_tri_hi < 0:
            return
        rows: Dict[int, List[int]] = {}
        for t, track in enumerate(tracks):
            v = t % 3
            current, repeat, operand = 1, 1, False
            for b in track:
                if operand:              # $FF's restart position
                    operand = False
                    continue
                if b == 0xFF:            # patterns.GT_ORDER_RESTART
                    operand = True
                    continue
                if 0xE0 <= b < 0xFF:     # a transpose, no row of its own
                    continue
                if 0xD0 <= b < 0xE0:     # patterns.GT_REPEAT: the NEXT entry
                    repeat = b - 0xD0 + 1
                    continue
                if b >= len(patterns):
                    continue
                pat = patterns[b]
                for _ in range(repeat):
                    for r in range(0, len(pat), 4):
                        if pat[r] == 0xFF:   # patterns.GT_END_PATTERN
                            break
                        if pat[r + 1]:
                            current = pat[r + 1]
                        if first_note <= pat[r] <= last_note:
                            rows.setdefault(current - lead - 1,
                                            [0, 0, 0])[v] += 1
                repeat = 1
        own = (self.pulse_tri_lo, self.pulse_tri_hi)
        for rec, per_voice in rows.items():
            best = max(range(3), key=lambda v: (per_voice[v], -v))
            pair = self.pulse_tri_voice_bounds[best]
            if rec >= 0 and pair != own:
                self.pulse_tri_record_bounds[rec] = pair


def _addr16(data: bytes, lo_pos: int, hi_pos: int) -> int:
    return data[hi_pos] * 256 + data[lo_pos]


def _base_ok(label: str, offset: int, data_len: int, log: Logger) -> bool:
    """True if a table base offset lands inside the data section.

    Signature matching gives no guarantee that the address it extracts is
    meaningful: a fingerprint can match a byte sequence that is not really the
    player's table-read instruction, and the operand then points anywhere. The
    per-read guards downstream stop that from crashing, but on their own they
    turn a wholly bogus detection into a structurally valid, musically empty
    .sng -- a silent failure that reads as success. Rejecting the base here
    makes it a loud one.
    """
    if 0 <= offset < data_len:
        return True
    log(f"*** {label} ADDRESS OUT OF RANGE (offset {offset}, file {data_len} bytes) ***")
    return False


def _span_warn(label: str, offset: int, count: int, data_len: int, log: Logger) -> None:
    """Warn when a table's *extent* runs past EOF, without rejecting it.

    Unlike a bad base this is recoverable -- the entry count is inferred, not
    read, so an over-long table usually means the count is wrong rather than
    the address. Callers bounds-check each entry, so the usable prefix still
    converts; this only surfaces that some entries were unreachable.
    """
    if count > 0 and offset >= 0 and offset + count > data_len:
        log(f"*** {label} TABLE EXTENDS PAST EOF "
            f"({offset}+{count} > {data_len}), ENTRIES WILL BE SKIPPED ***")


# --- The "digi" engine -----------------------------------------------------
#
# A later Hubbard engine, shared by nine corpus files, that none of the classic
# signatures can read. Two things defeat them:
#
#  1. Its pointer tables are *interleaved* -- one table holds lo,hi,lo,hi and
#     the player doubles the index (`ASL` / `TAY` / `LDA table,Y` /
#     `LDA table+1,Y`). The classic "entry count = HI - LO - 1" then yields
#     zero patterns, because HI is one byte past LO rather than a table away.
#
#  2. The table the orderlist-read instruction names is a *runtime* one, all
#     zeroes on disk, filled in at init. The authored pointers sit 8 bytes
#     further on (4 voices x 2 bytes of runtime pointer), and the pattern table
#     10 past those.
#
# Off the Cuff, $10AD:
#     10AD  BD 2F 18  LDA $182F,X      ; runtime pointer, zero-filled on disk
#     10B7  BC 42 16  LDY $1642,X
#     10BA  B1 F8     LDA ($F8),Y      ; orderlist byte
#     10E5  0A A8     ASL / TAY        ; pattern number * 2
#     10E7  B9 41 18  LDA $1841,Y      ; pattern lo  ) interleaved,
#     10EC  B9 42 18  LDA $1842,Y      ; pattern hi  ) one byte apart
#
# The two signatures are read independently -- one names $182F, the other
# $1841 -- and `$182F + 18 == $1841` in every file of this family. That
# relation is the discriminator: six further files match both code shapes but
# fail it, and SIDId identifies every one of those as Jason_Page/RobTracker,
# a related engine whose tables sit elsewhere.
DIGI_TRACKS = "BD ?? ?? 85 ?? BD ?? ?? 85 ?? BC ?? ?? B1"
DIGI_PATTERN = "9D ?? ?? 4C ?? ?? 0A A8 B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? BC"
DIGI_RUNTIME_TABLE_LEN = 8   # 4 voices x 2 bytes, zero on disk
DIGI_TRACK_TO_PATTERN = 10   # authored orderlist pointers -> pattern pointers
DIGI_VOICES = 4              # the fourth carries the sample channel


def _digi_entry_ok(sid: SidFile, k: int) -> bool:
    """True if an interleaved table entry at file offset k resolves in-file."""
    data = sid.data
    if k < 0 or k + 1 >= len(data):
        return False
    off = sid.to_offset(data[k + 1] * 256 + data[k])
    return 1 < off < len(data)


# `LDA voice_instr,X / STX save / ASL ASL ASL / TAX / LDA record+2,X`: the
# player turning a voice's instrument *number* into a record offset. Records
# are 8 bytes, so the three shifts are the multiply, and the load that follows
# names the record's waveform field -- two bytes into the table.
#
# This fingerprints the load rather than the store, which is what makes it
# work where the store-shaped signatures do not, and it yields two addresses
# at once: the instrument table (operand of the second `LDA`, minus 2) and the
# per-voice instrument array the first `LDA` indexes.
INSTRUMENT_INDEX_SHAPE = "BD ?? ?? 8E ?? ?? 0A 0A 0A AA BD ?? ??"


def _count_instruments(data: bytes, start: int, stride: int, log: Logger) -> int:
    """Records whose `+2` waveform byte is a waveform, walking at `stride`.

    TWO defects lived in this loop and they are INDEPENDENT -- each was
    measured with the other held off, because a pair shipped together reads as
    one number. The gate-clear waveforms (see `WAVEFORMS`) move Chimera,
    Devils_Galop and Saboteur_II; the end-of-file peek below moves Confuzion
    and nothing else.

    A function rather than a loop in `detect()` because it has to run TWICE:
    once where the instrument table is found, and again if a later chain
    changes `instr_stride` under it. See the re-take after the
    interleaved-classic rescue for what the single-call version cost.

    Guard the read itself. The loop only bounds-checks `j` after advancing, so
    an out-of-range `start` crashed on the very first iteration and a negative
    one would have silently indexed from the end of the file. Both are
    start-address problems, so that check only fires on the first pass -- the
    post-advance check still governs the count.
    """
    j = start + 2
    n = 0
    while True:
        if j < 0 or j >= len(data):
            log("*** CAN'T FIND INSTRUMENT-END, SET TO DEFAULT (1 INSTRUMENT) ***")
            return n
        if data[j] not in WAVEFORMS:
            return n
        # **The test is whether THIS record is complete, not whether the NEXT
        # one's waveform byte is readable.** The old peek advanced first and
        # returned without the `n += 1` the passed waveform test had already
        # earned, so it required `stride - 2` more bytes than the record
        # actually occupies. That is stricter than the format by most of a
        # record, and it split the two corpus files whose table abuts the end
        # of the file in opposite directions:
        #
        #   Confuzion    record 11 spans [2500, 2508) of a 2508-byte file --
        #                COMPLETE, and was being dropped (11 read, 12 real).
        #   Action_Biker record 12 spans [3129, 3137) of a 3136-byte file --
        #                its `+2` byte IS readable and the record is one byte
        #                short, so it must NOT be counted.
        #
        # Counting on the readable `+2` byte alone gets Confuzion right and
        # Action_Biker WRONG: it emitted a record from truncated bytes and the
        # conversion died with an IndexError. The corpus byte-hash is what
        # said so -- the suite was green. Completeness gets both right.
        if j - 2 + stride > len(data):
            log("*** CAN'T FIND INSTRUMENT-END, SET TO DEFAULT (1 INSTRUMENT) ***")
            return n
        n += 1
        j += stride


def _find_instrument_index(sid: SidFile, det: Detection, log: Logger,
                           search: Optional[Callable[[str], int]] = None) -> int:
    """Locate the per-voice instrument array, and return the match offset.

    Fills `det.initial_instruments` with the array's image bytes: the
    instrument each voice sounds until one of its patterns selects another.
    The player writes this array only when a pattern carries an instrument
    byte, so for a voice whose first pattern carries none -- 41 of the
    corpus's 821 voice orderlists -- the image value is the whole answer.
    Goattracker has no equivalent: gplay.c:223 starts every channel on
    instrument 1, which this converter writes as the empty "Clear Voice"
    record, so those voices come out silent. See
    tracks.apply_initial_instruments.

    Returns -1 when the shape is absent, which leaves every caller on its
    existing path.
    """
    data = sid.data
    i = (search or _windowed_search(data, 0, len(data)))(INSTRUMENT_INDEX_SHAPE)
    if i <= -1:
        return -1
    _read_instrument_array(sid, det, log, _addr16(data, i + 1, i + 2))
    return i


def _read_instrument_array(sid: SidFile, det: Detection, log: Logger,
                           array: int) -> None:
    """Fill `det.init_instrument` and `det.initial_instruments` from the
    per-voice instrument array at C64 address `array`."""
    data = sid.data
    det.init_instrument = _find_init_instrument(data, array)
    off = sid.to_offset(array)
    if off < 0 or off + 3 > len(data):
        return
    det.initial_instruments = tuple(data[off:off + 3])
    log("Initial instruments.....: "
        + " ".join(f"${b:02X}" for b in det.initial_instruments))
    if det.init_instrument is not None:
        log(f"Init instrument.........: ${det.init_instrument:02X} on every "
            "voice (the player's init writes it, not the file image above)")


# The per-voice instrument index in ZERO PAGE, with the control byte written
# to the SID on the SAME path (Samantha_Fox_Strip_Poker `$70FB`):
#
#     LDA idx,X / STX save / ASL ASL ASL / TAX
#     LDA rec+2,X / STA tmp / LDA rec+2,X / AND mask / STA $D404,Y
#
# That path runs every frame for every voice, rests included, so a voice
# whose first rows are rests already shows the held instrument's waveform
# (`pre_note_wave.py`). The shape is strict on purpose: Mega_Apocalypse and
# Spellbound share the zero-page index load, but Mega_Apocalypse writes no
# control byte before a voice's first note (siddump, subtune 0) and
# Spellbound's write is behind a flag, so a looser spelling would claim a
# latch they do not show.
ZP_INDEX_CTRL_SHAPE = "B5 ?? 86 ?? 0A 0A 0A AA BD ?? ?? 85 ?? BD ?? ?? 25 ?? 99 04 D4"


def _find_zp_start_instrument(sid: SidFile, det: Detection, log: Logger) -> None:
    """Fill `det.zp_start_instrument` (0) for a zero-page index player whose
    cell nothing but the pattern reader writes.

    The cell's only writer must be one `STA zp,X` (`95 zp`): an init that
    seeds it would make the start instrument that value, which this does not
    read. A fresh machine (siddump, every subtune) holds the cell at 0, the
    instrument record 0. Consulted only where the absolute-array shape found
    nothing, so it can never move a file that already reads."""
    if det.initial_instruments or det.init_instrument is not None:
        return
    data = sid.data
    i = search_file(data, ZP_INDEX_CTRL_SHAPE)
    if i <= -1 or det.instr_start < 0:
        return
    table = sid.to_address(det.instr_start)
    first, second = _addr16(data, i + 9, i + 10), _addr16(data, i + 14, i + 15)
    if first != second or first != table + 2:
        return
    zp = data[i + 1]
    writers = 0
    for op in (0x85, 0x95, 0x86, 0x84, 0x94, 0xE6, 0xF6, 0xC6, 0xD6):
        k = data.find(bytes((op, zp)))
        while k != -1:
            writers += 1 if op == 0x95 else 2
            k = data.find(bytes((op, zp)), k + 1)
    if writers != 1:
        return
    det.zp_start_instrument = 0
    log(f"Zero-page start instr...: ${zp:02X} is written only by the pattern "
        "reader; every voice starts on record 0")


# The same load as `INSTRUMENT_INDEX_SHAPE` with the record multiply spelled
# as FOUR shifts: the stride-16 players (After_8, One_on_One, Powerplay, ...)
# have 16-byte records, so `ASL x4`, and the 3-shift shape cannot match them.
# One byte longer, so the table operand sits at +12/+13 instead of +11/+12.
# Consulted ONLY by `_reconcile_instrument_index`: to pick the tune player's
# array out of a file with several players, and -- as a rescue, where the
# 3-shift shape matched NOWHERE -- to read the array of the 7 stride-16
# players (After_8, Kings_of_the_Beach_intro, Mr_Meaner, Off_the_Cuff,
# Pygmies_Revenge, Rikky, Rock_Tells_the_Tale) that match this spelling alone.
# Measured at 40cc8e5: the rescue moves no byte under presets (0 of 89) nor
# with `initial_instrument` forced (0 of the 7), and the init it reads (`$0F`)
# is what siddump finds in all three slots at frame 0 of subtunes 0-2, where
# the file image (`$13 $09 $16`) is not.
INSTRUMENT_INDEX_SHAPE_ASL4 = "BD ?? ?? 8E ?? ?? 0A 0A 0A 0A AA BD ?? ??"


def _reconcile_instrument_index(sid: SidFile, det: Detection, log: Logger,
                                idx: int) -> None:
    """Check that the array `_find_instrument_index` read belongs to the
    player whose instrument table was found, and re-read it if not.

    The shape is found by a first-match search, but a file can carry several
    players: One_on_One holds four, and its first 3-shift match sits in a
    stride-8 copy at $894F whose array ($3689, image `3F 42 88`, init `$04`)
    is not the tune player's. The tune player is stride 16, spells the
    multiply `ASL x4`, reads its instrument table at $1228 through the array
    at $1199 and starts every voice on `$0F` (siddump, subtune 0, frame 0:
    `0F 0F 0F`; `$3689` shows `3F 42 88`). Powerplay_Hockey is the same:
    the cue engine's $3B0E (`00 01 01`, init `$0B`) against the tune
    engine's $4971 (`0F 0F 0F`).

    The test is the one the shape already makes testable: the second `LDA`
    names the instrument table (operand - 2), and that must be the table
    `detect` located. Where it is, nothing changes -- 75 of the 77 corpus
    files with a match agree and are not touched. Where it is not, the first
    match whose table agrees (either spelling) supplies the array; and if none
    does, the reading is dropped, since it is evidence about another player.

    **The rescue.** Where the 3-shift shape matched nowhere (`idx < 0`) nothing
    was read, so there is nothing to second-guess: the first ASL4 load naming
    the table supplies the array. That is After_8, Kings_of_the_Beach_intro,
    Mr_Meaner, Off_the_Cuff, Pygmies_Revenge, Rikky and Rock_Tells_the_Tale;
    no match naming the table leaves them as they were.
    """
    if det.instr_start < 0:
        return
    data = sid.data
    table = sid.to_address(det.instr_start)
    if idx < 0:
        # The rescue: the 3-shift shape matched nowhere, so nothing was read
        # and there is no other player's reading to second-guess. The stride-16
        # players (After_8, Mr_Meaner, ...) spell the multiply `ASL x4`; take
        # the first such load whose second `LDA` names the table `detect`
        # located. Consulted only here -- a first reading is never replaced.
        for i in _search_all(data, INSTRUMENT_INDEX_SHAPE_ASL4, limit=16):
            if _addr16(data, i + 12, i + 13) - 2 == table:
                _read_instrument_array(sid, det, log,
                                       _addr16(data, i + 1, i + 2))
                return
        return
    if _addr16(data, idx + 11, idx + 12) - 2 == table:
        return
    for shape, op in ((INSTRUMENT_INDEX_SHAPE, 11),
                      (INSTRUMENT_INDEX_SHAPE_ASL4, 12)):
        for i in _search_all(data, shape, limit=16):
            if _addr16(data, i + op, i + op + 1) - 2 == table:
                array = _addr16(data, i + 1, i + 2)
                det.initial_instruments, det.init_instrument = (), None
                log(f"Instrument index array..: ${array:X} (the first match "
                    f"names another player's table; ${table:X} is this one's)")
                _read_instrument_array(sid, det, log, array)
                return
    det.initial_instruments, det.init_instrument = (), None
    log("Instrument index array..: dropped (the only match names a table "
        f"other than ${table:X})")


def _find_init_instrument(data: bytes, array: int) -> Optional[int]:
    """The instrument index the player's init stores into the per-voice array
    at `array`, or None.

    The init loop clears the SID and seeds the player's state for all three
    voices at once:

        99 06 D4   STA $D406,Y         ; ... the SID clear
        A9 1B      LDA #$1B
        9D 55 09   STA array,X         ; <- the instrument every voice starts on
        CA         DEX
        10 xx      BPL

    so a tune that runs it starts all three voices on the same value,
    whatever the file image of the array holds -- the image is a snapshot of
    whatever the ripper last played, and differs: Knucklebusters' image is
    `$1B $13 $0B` against an init that writes `$1B` to all three, Delta's
    `$10 $12 $0F` against `$05`. 36 corpus players carried the idiom (43
    with the stride-16 rescue of `_reconcile_instrument_index`)
    (`tests/test_init_instrument.py` re-derives the list and checks each
    against a siddump of frame 0); the rest never store an immediate there,
    and the image stays the only reading. Not every subtune runs the loop
    (26 of 166 start on the image: `note_passes._track_start`).

    The `CA 10` that closes the loop is part of the signature: it is what
    says the store covers every voice rather than one. Matches that disagree
    return None. Read off the bytes, never the file image; whether the index
    names a record that exists is the caller's question (`instr_used` is
    not known yet here)."""
    lo, hi = array & 0xFF, array >> 8
    found = set()
    k = data.find(bytes((0x9D, lo, hi, 0xCA, 0x10)))
    while k != -1:
        if k >= 2 and data[k - 2] == 0xA9:
            found.add(data[k - 1])
        k = data.find(bytes((0x9D, lo, hi, 0xCA, 0x10)), k + 1)
    return found.pop() if len(found) == 1 else None


# The same interleaved-table engine as `_detect_digi`, in a build whose
# authored orderlist table and pattern table are NOT adjacent.
#
# Six corpus files carry it -- Go_Go_Dash, Lion_Heart, Pacific_Coast,
# Radio_ACE, Sun_Never_Shines and Lakers_vs_Celtics -- and every one refused
# with NO HUBBARD PLAYER DETECTED while `detect()` was in fact finding their
# instrument table, frequency table, `pulse_bounds` and `pitch_seq` unaided.
# Only `pattern_lo/hi` and `track_lo/hi` were missing.
#
# BOTH of `_detect_digi`'s signatures already match these files: the track
# read at Lion_Heart `$1104 LDA $1B3B,X / STA $F8 / LDA $1B3F,X / STA $F9 /
# LDY $1A31,X / LDA (..),Y`, and the pattern read at `$1138 ASL A / TAY /
# LDA $1D50,Y / STA $FA / LDA $1D51,Y / STA $FB`. What rejected them is the
# `pattern == tracks + DIGI_TRACK_TO_PATTERN` adjacency, and that relation is
# a property of the digi BUILD rather than of the engine: here the pattern
# table sits at $1D50 where the relation wants $1B4D. The pattern address is
# read straight out of the instruction that names it, so nothing is lost by
# not requiring it to sit anywhere in particular.
#
# WHY THIS IS A SEPARATE CHAIN AND NOT A RELAXED `_detect_digi`. That
# function also sets `instr_stride = 16` and `pattern_dialect = "digi"`, and
# these files are 8-byte records read by the classic grammar -- detection
# already gets both right. Only the interleaved TABLE half is shared, so only
# that half is taken here.
#
# WHY IT IS CONSULTED LAST. Measured over the corpus, `DIGI_TRACKS` and
# `DIGI_PATTERN` both match FIFTEEN files, and NINE of them already convert
# (After_8, Kings_of_the_Beach_intro, Mr_Meaner, Off_the_Cuff,
# One_on_One_Jordan_vs_Bird, Powerplay_Hockey_USA_vs_USSR, Pygmies_Revenge,
# Rikky, Rock_Tells_the_Tale). Those nine reach their tables through the
# classic chains, and a chain that set `track_lo`/`pattern_lo` unconditionally
# would overwrite nine working files with an interleaved reading of a
# non-interleaved table. Gating on the classic chains having found nothing is
# the same rule `find_relocation`, `find_init_writes` and
# `INSTRUMENT_INDEX_SHAPE` follow: it can rescue a file that reads nothing and
# can never disturb one that reads correctly.
INTERLEAVED_CLASSIC_VOICES = 3
# Three, not `DIGI_VOICES`. The copy loop that populates the runtime table
# ends `CPY #$04`, which is about how many pointers it COPIES; the play loop's
# own bound is a separate cell holding **2**, so X runs 2..0. Read on all six:
# the bound cell is 2 and the per-voice SID offset table is `[0, 7, 14, 0]` --
# three real voices at $D400/$D407/$D40E and a fourth entry that duplicates
# voice 0. Nothing writes the bound cell, so it is a file-image constant.


def _detect_interleaved_classic(sid: SidFile, det: Detection,
                                log: Logger) -> bool:
    """Interleaved track/pattern tables under the classic grammar.

    Consulted only where the classic chains found neither table. Returns True
    when it filled both, leaving every other field as detection had it.
    """
    data = sid.data
    it, ip = search_file(data, DIGI_TRACKS), search_file(data, DIGI_PATTERN)
    if it <= -1 or ip <= -1:
        return False
    runtime = _addr16(data, it + 1, it + 2)
    tracks = runtime + DIGI_RUNTIME_TABLE_LEN
    pattern = _addr16(data, ip + 9, ip + 10)

    lo, plo = sid.to_offset(tracks), sid.to_offset(pattern)
    if not (_base_ok("TRACKS LO", lo, len(data), log)
            and _base_ok("PATTERN LO", plo, len(data), log)):
        return False

    # The runtime table is written by the init routine and is ZERO in the file
    # image -- that is what makes `runtime + 8` rather than `runtime` the
    # authored table, and checking it is what stops this reading a build whose
    # runtime block holds real pointers.
    rt = sid.to_offset(runtime)
    if rt < 0 or rt + DIGI_RUNTIME_TABLE_LEN > len(data):
        return False
    if any(data[rt + k] for k in range(DIGI_RUNTIME_TABLE_LEN)):
        return False

    # Every voice's pointer must resolve before the layout is believed, the
    # same check `_detect_digi` requires and for the same reason: matching the
    # code shape is not proof the tables are interleaved here.
    if not all(_digi_entry_ok(sid, lo + v * 2)
               for v in range(INTERLEAVED_CLASSIC_VOICES)):
        return False
    if not _digi_entry_ok(sid, plo):
        return False

    log(f"Found Tracks LO at......: ${tracks:X} (interleaved, init-written)")
    log(f"Found Pattern LO at.....: ${pattern:X} (interleaved)")
    det.table_stride = 2
    det.track_voices = INTERLEAVED_CLASSIC_VOICES
    det.pattern_dialect = "ilv"
    # SIXTEEN-byte records, like the digi engine this shares its tables with --
    # and the previous version of this function left the classic 8 in place on
    # the reasoning that "these files are 8-byte records detection already reads
    # correctly". That was wrong, and the player says so in one instruction:
    # the note path does `$1248 LDA $1A49,X / ASL ASL ASL ASL / TAX /
    # $1256 LDA $1B52,X`, four shifts is x16, and $1B52 is seven bytes past the
    # $1B4B the instrument chain already found. With a stride of 8 every record
    # after the first is read from the middle of its predecessor.
    det.instr_stride = 16
    det.track_lo, det.track_hi = lo, lo + 1
    det.pattern_lo, det.pattern_hi = plo, plo + 1
    # One subtune. The header says so on all six, and the copy loop agrees the
    # hard way: it indexes its source with `subtune * 4` while consuming eight
    # bytes per subtune, so a second subtune would overlap the first by four.
    # Claiming more than one would read pointers no player of this build can
    # reach.
    det.subtunes_available = 1
    used = 0
    while _digi_entry_ok(sid, plo + used * 2):
        used += 1
    det.pattern_used = used - 1
    log(f"Pattern used............: ${det.pattern_used:X}")
    return det.pattern_used >= 0



def _detect_digi(sid: SidFile, det: Detection, log: Logger) -> bool:
    """Recognise the interleaved-table engine, or leave `det` untouched."""
    data = sid.data
    it, ip = search_file(data, DIGI_TRACKS), search_file(data, DIGI_PATTERN)
    if it <= -1 or ip <= -1:
        return False
    runtime = _addr16(data, it + 1, it + 2)
    pattern = _addr16(data, ip + 9, ip + 10)
    tracks = runtime + DIGI_RUNTIME_TABLE_LEN
    if pattern != tracks + DIGI_TRACK_TO_PATTERN:
        return False

    lo = sid.to_offset(tracks)
    plo = sid.to_offset(pattern)
    if not (_base_ok("DIGI TRACKS", lo, len(data), log)
            and _base_ok("DIGI PATTERN", plo, len(data), log)):
        return False

    # Matching the code shape and the table offset is not proof the tables are
    # really interleaved here: Powerplay Hockey matches both signatures and the
    # +18 relation, yet its orderlist table is the classic lo,lo,lo,hi,hi,hi
    # layout, and reading it two-byte-interleaved yields $DEDA -- 43352 bytes
    # into an 11598-byte file. Require subtune 0's pointers to resolve before
    # believing the layout; otherwise leave the file to the classic chains.
    if not all(_digi_entry_ok(sid, lo + v * 2) for v in range(DIGI_VOICES)):
        return False

    log(f"Found Tracks LO at......: ${tracks:X} (interleaved)")
    log(f"Found Pattern LO at.....: ${pattern:X} (interleaved)")
    det.table_stride = 2
    det.instr_stride = 16
    det.pattern_dialect = "digi"
    det.track_voices = DIGI_VOICES
    det.track_lo, det.track_hi = lo, lo + 1
    det.pattern_lo, det.pattern_hi = plo, plo + 1
    # The orderlist table runs from `tracks` to `pattern`, so its extent says
    # how many subtunes there really are -- one, in every file of this family.
    # Powerplay Hockey's header claims ten; reading them walks straight into
    # the pattern table and returns 4119 references to 45 patterns.
    det.subtunes_available = max(
        1, DIGI_TRACK_TO_PATTERN // (2 * DIGI_VOICES))
    # Interleaved tables carry no count -- there is no second table whose
    # distance reveals it -- so take every entry that still resolves inside the
    # file. The table is followed by pattern data, which reads as wild
    # addresses, so this stops at the real end.
    used = 0
    while _digi_entry_ok(sid, plo + used * 2):
        used += 1
    det.pattern_used = used - 1
    log(f"Pattern used............: ${det.pattern_used:X}")
    return det.pattern_used >= 0


# --- The "command table" engine --------------------------------------------
#
# A third pattern grammar, used by Chicken Song ($10A0) and Hollywood or Bust
# ($04A9). Its orderlist is version 0's, and its tables are found by the
# classic chains, so only the pattern-byte grammar differs -- but it differs
# completely:
#
#     10A0  B1 FD     LDA (patt),Y
#     10A2  10 15     BPL $10B9          ; < $80 -> a note event
#     10A4  29 0F     AND #$0F           ; >= $80 -> a command, low nibble
#     10A6  AA        TAX                ;   indexes a jump table...
#     10A7  BD 38 17  LDA $1738,X        ;   ...whose LO half is here
#     10AA  8D B7 10  STA $10B7          ;   (self-modifying JMP operand)
#     10AD  BD 3E 17  LDA $173E,X        ;   ...and HI half here
#
#     10B9  9D 93 15  STA $1593,X        ; note event: keep the status byte
#     10BF  29 1F     AND #$1F           ; low 5 bits are an INDEX...
#     10C1  AA        TAX
#     10C2  BD BE 14  LDA $14BE,X        ; ...into a note-DURATION table
#     10C8  9D 90 15  STA $1590,X        ;    (6 12 24 36 72 48 96 18)
#     10CE  2C A1 15  BIT $15A1
#     10D1  50 03     BVC $10D6          ; bit 6 clear -> a note byte follows
#     10D6  C8 ...    INY / LDA (patt),Y ; note; bit 7 is a flag (AND #$7F)
#
# Three things the classic decoder gets wrong here, in order of damage:
#   * the low 5 bits are a table index, not a frame count -- so every event's
#     length was wrong, and the file's whole rhythm with it;
#   * bit 7 of the status byte is not "an operand follows", it makes the byte
#     a command with its own operand count, so the byte stream desynchronised
#     at the first one;
#   * the instrument comes from a command, not from a per-event operand.
#
# Everything the decoder needs is read out of the code rather than assumed:
# the two jump-table halves are adjacent, so their distance is the command
# count (the same trick §4.2 uses for the pattern table), and each handler's
# operand count is its INY count minus one -- one INY to reach the operand,
# one to step past the last of them before jumping back to the fetch.
CMDTABLE_DISPATCH = "B1 ?? 10 ?? 29 0F AA BD ?? ?? 8D ?? ?? BD ?? ?? 8D ?? ??"
CMDTABLE_DURATION = "9D ?? ?? 8D ?? ?? 29 1F AA BD ?? ??"
CMDTABLE_INSTR_CELL = "BD ?? ?? 0A 0A 0A"
CMDTABLE_MAX_COMMANDS = 16      # the dispatch masks with AND #$0F

# The command-table engine's pitch slide, which its decoder consumed for length
# and dropped. Hollywood or Bust $071B, Chicken Song $1301 -- byte for byte the
# same routine:
#
#     071B  BD 9A 09  LDA dir,X          ; operand 2, raw
#     071E  10 1C     BPL up             ; bit 7 clear -> add, set -> subtract
#     0720  38        SEC
#     0721  BD 97 09  LDA freqlo,X
#     0724  FD A5 09  SBC steplo,X       ; operand 1 is the step's LOW half
#     0727  9D 97 09  STA freqlo,X / STA $D400,Y
#     072D  BD 94 09  LDA freqhi,X
#     0730  FD 9D 09  SBC stephi,X       ; operand 2 AND #$3F is the HIGH half
#     0733  9D 94 09  STA freqhi,X / STA $D401,Y
#
# and its handler ($084D / $1430) stores the three operands in one order in
# both files: step low, direction-and-high raw, then a per-voice delay counter
# ($09A8,X) that holds the slide off for that many frames. Goattracker has no
# per-command onset delay, so that third operand is read and dropped -- an
# approximation, and the only one in this mapping.
#
# Note the shape is the *high-first* dialect again (SLIDE_HIGH_FIRST_SHAPE):
# `AND #$3F` for the high half. The direction is bit 7 here rather than a CMP
# threshold, because the two bytes are separate pattern operands.
CMDTABLE_SLIDE_SHAPE = ("BD ?? ?? 10 ?? 38 BD ?? ?? FD ?? ?? 9D ?? ?? 99 00 D4 "
                        "BD ?? ?? FD ?? ?? 9D ?? ?? 99 01 D4")


def _handler_operands(data: bytes, off: int, instr_cell: int):
    """(operand count, sets-the-instrument) for one command handler.

    Walks until the JMP back to the fetch point, counting INY. Sizes are
    taken from the handful of opcodes these handlers are built from; anything
    else is assumed one byte, which is safe because the walk stops at the
    first JMP or RTS either way.
    """
    size = {0xA9: 2, 0xB1: 2, 0x9D: 3, 0x29: 2, 0x8D: 3, 0xBD: 3, 0xB9: 3}
    iny = 0
    sets_instr = False
    for _ in range(40):
        if not 0 <= off < len(data):
            return None, False
        b = data[off]
        if b == 0xC8:               # INY
            iny += 1
            off += 1
            continue
        if b in (0x4C, 0x60):       # JMP back / RTS
            break
        if b == 0x9D and off + 2 < len(data):
            if (data[off + 1] | data[off + 2] << 8) == instr_cell:
                sets_instr = True
        off += size.get(b, 1)
    else:
        return None, False
    return max(0, iny - 1), sets_instr


def _cmdtable_slide(sid: SidFile, data: bytes, cmd_lo: int, cmd_hi: int,
                    count: int) -> Tuple[int, int]:
    """(command index, high-half mask) of the cmdtable pitch slide, or (-1, 0).

    The consumer names the cells; the handler that fills them names the
    command. Requiring both, and requiring the handler to store them in the
    order the consumer reads them, is what makes this a reading rather than a
    guess -- a file whose handler differs returns -1 and keeps the old
    behaviour of dropping the command, which is an under-read.
    """
    at = search_file(data, CMDTABLE_SLIDE_SHAPE)
    if at < 1:
        return -1, 0
    dir_cell = data[at + 1] | data[at + 2] << 8
    lo_cell = data[at + 10] | data[at + 11] << 8
    for c in range(count):
        if cmd_hi + c >= len(data):
            break
        handler = sid.to_offset(data[cmd_lo + c] | data[cmd_hi + c] << 8)
        if not 0 < handler < len(data):
            continue
        stores, mask = [], 0
        for k in range(handler, min(handler + 30, len(data) - 2)):
            if data[k] == 0x9D:
                stores.append(data[k + 1] | data[k + 2] << 8)
            elif data[k] == 0x29 and len(stores) == 2:
                mask = data[k + 1]
            elif data[k] == 0x4C:
                break
        if stores[:2] == [lo_cell, dir_cell] and mask:
            return c, mask
    return -1, 0


# The command-table engine's per-voice TRANSPOSE. Its note fetch adds a cell
# to every note before the frequency lookup -- Hollywood or Bust $04F0,
# Chicken Song $10E7 (which adds a second, restart-creep cell after it):
#
#     04F0  29 7F     AND #$7F           ; strip the legato flag
#     04F2  18        CLC
#     04F3  7D C7 09  ADC $09C7,X        ; <- the transpose cell
#     04F6  9D 7A 09  STA $097A,X
#     04F9  0A / A8   ASL / TAY          ; index the frequency table
#
# and exactly one command handler writes that cell, `$85 nn` in both files
# (Hollywood $0896, Chicken Song $1479):
#
#     0896  C8        INY
#     0897  B1 4D     LDA ($4D),Y        ; the operand
#     0899  9D C7 09  STA $09C7,X        ; <- the same cell
#     089C  C8        INY
#     089D  4C A9 04  JMP fetch
#
# An 8-bit add, so the operand is SIGNED: Hollywood's $F4 is -12. The
# handler assigns rather than accumulates, and the cell persists across
# patterns and across the tune's restart -- the same semantics as a
# Goattracker orderlist transpose, which is what tracks.py emits it as.
# The decoder (patterns._build_raw_pattern_cmdtable) read it for length and
# dropped it until v0.5.487; measured on the corpus, the command sits at a
# pattern start in every use but one, and that one follows a single rest.
CMDTABLE_TRANSPOSE_FETCH = "29 7F 18 7D ?? ??"


def _cmdtable_transpose(sid: SidFile, data: bytes, cmd_lo: int, cmd_hi: int,
                        count: int) -> int:
    """Command index of the cmdtable transpose, or -1.

    Same discipline as _cmdtable_slide: the fetch names the cell and the
    handler that stores it names the command, and both are required. The
    handler must be the bare `INY / LDA (zp),Y / STA cell,X / INY / JMP`
    shape -- a handler that also does something else is not a plain assign.
    """
    at = search_file(data, CMDTABLE_TRANSPOSE_FETCH)
    if at < 1:
        return -1
    cell = data[at + 4] | data[at + 5] << 8
    found = -1
    for c in range(count):
        if cmd_hi + c >= len(data):
            break
        h = sid.to_offset(data[cmd_lo + c] | data[cmd_hi + c] << 8)
        if not 0 < h or h + 8 > len(data):
            continue
        b = data[h:h + 8]
        if (b[0] == 0xC8 and b[1] == 0xB1 and b[3] == 0x9D
                and (b[4] | b[5] << 8) == cell
                and b[6] == 0xC8 and b[7] == 0x4C):
            if found >= 0:
                return -1       # two handlers write the cell: not a reading
            found = c
    return found


def _detect_cmdtable(sid: SidFile, det: Detection, log: Logger) -> bool:
    """Recognise the command-table pattern grammar, or leave `det` untouched."""
    data = sid.data
    disp = search_file(data, CMDTABLE_DISPATCH)
    dur = search_file(data, CMDTABLE_DURATION)
    cell = search_file(data, CMDTABLE_INSTR_CELL)
    if min(disp, dur, cell) <= -1:
        return False

    cmd_lo = sid.to_offset(_addr16(data, disp + 8, disp + 9))
    cmd_hi = sid.to_offset(_addr16(data, disp + 14, disp + 15))
    duration = sid.to_offset(_addr16(data, dur + 10, dur + 11))
    instr_cell = _addr16(data, cell + 1, cell + 2)
    count = cmd_hi - cmd_lo
    if not 1 <= count <= CMDTABLE_MAX_COMMANDS:
        return False
    if not (_base_ok("COMMAND TABLE", cmd_lo, len(data), log)
            and _base_ok("COMMAND TABLE HI", cmd_hi, len(data), log)
            and _base_ok("DURATION TABLE", duration, len(data), log)):
        return False

    operands, instrument = [], -1
    for c in range(count):
        if cmd_hi + c >= len(data):
            return False
        handler = sid.to_offset(data[cmd_lo + c] | data[cmd_hi + c] << 8)
        n, is_instr = _handler_operands(data, handler, instr_cell)
        if n is None:
            return False
        operands.append(n)
        if is_instr and instrument < 0:
            instrument = c
    if instrument < 0:
        return False        # no handler feeds the instrument index: not this engine

    det.pattern_dialect = "cmdtable"
    det.duration_table = duration
    det.cmd_operands = tuple(operands)
    det.cmd_instrument = instrument
    det.cmd_instr_cell = instr_cell
    det.cmd_slide, det.cmd_slide_mask = _cmdtable_slide(
        sid, data, cmd_lo, cmd_hi, count)
    if det.cmd_slide >= 0:
        log(f"Pattern slide command...: ${0x80 + det.cmd_slide:02X} "
            f"(low, high & ${det.cmd_slide_mask:02X} + bit 7 direction, delay)")
    det.cmd_transpose = _cmdtable_transpose(sid, data, cmd_lo, cmd_hi, count)
    if det.cmd_transpose >= 0 and det.read_track_version == 0:
        # Version 0's reader, but the emitted orderlist now carries
        # Goattracker transposes ($E0-$FE), so the command floor has to move
        # -- see patterns.command_floor. Version 0's own floor is $FF, and
        # reindex_tracks would drop every transpose byte as a dangling
        # pattern reference under it.
        det.read_track_version = 11
        log(f"Pattern transpose cmd...: ${0x80 + det.cmd_transpose:02X} "
            "(signed, per voice, lifted into the orderlist; track reader 11)")
    log(f"Pattern grammar.........: command-table ({count} commands, "
        f"${0x80 + instrument:02X} sets the instrument)")
    log("Note durations..........: " + " ".join(
        str(data[duration + i]) for i in range(min(8, len(data) - duration))))
    return True


# --- The music / sound-effect split ----------------------------------------
#
# A PSID header's song count is not a count of tunes. Eight corpus files carry
# a rip whose init entry is a *dispatch*: the accumulator holds the subtune
# number, and everything below a constant is music while everything at or
# above it is one of the game's sound effects, which has its own routine, its
# own tables and nothing at all in the orderlist table:
#
#     1EC0  8D BF 1E  STA $1EBF     ; Knucklebusters, init $1EC0
#     1EC3  C9 03     CMP #$03      ; <- the split: three tunes
#     1EC5  B0 03     BCS $1ECA     ; >= 3 -> sound effect
#     1EC7  4C 0D 04  JMP $040D     ; music init
#     1ECA  38        SEC
#     1ECB  E9 03     SBC #$03      ; effect number = A - 3
#     1ECD  20 E1 1E  JSR $1EE1     ; -> $1EF0,X, a table of exactly 8 bytes
#     1ED0  20 40 1A  JSR $1A40     ; ...and a second player, at $1A00
#
# The constant is the number this converter should emit, and it is the only
# statement of it that comes from the player rather than from a guess about
# the track table's extent. `convert_tracks` already trims a trailing run of
# unusable subtunes, but that test can only see whether a pointer resolves --
# and SUBTUNES.md's own headline finding is that a resolving pointer is not
# evidence of music. This is: at the boundary the CMP names, every one of the
# eight files' pointer table stops being ordered. Warhawk's rows 0-8 run
# $1847..$1A14 and its row 9 is $6C16 $1840 $3C56, the row SUBTUNES.md
# already singled out as "one resolves, and it is not a subtune". The
# music init confirms the same number a second way: Warhawk's $1EF1 indexes
# two 9-byte tables at $159A and $15A3 with the subtune number.
#
# Read at the init address rather than by searching the file, because
# `CMP #imm / BCS / JMP` is a common enough shape that a free search would
# match player code everywhere. The BCS displacement is required to be
# exactly 3 -- the branch skips the JMP and nothing else, which is what makes
# the pair a two-way dispatch rather than a range check with a body.
SFX_DISPATCH_SCAN = 48          # bytes of the init routine to look through


def find_music_subtunes(sid: SidFile) -> Optional[int]:
    """How many subtunes are music, per the player's init dispatch, or None.

    Deliberately silent on a file that does not have the shape: every other
    player in the corpus reaches its music init unconditionally, and there is
    then nothing to say about the header's count that this module knows.
    """
    data = sid.data
    start = sid.to_offset(sid.init_addr)
    if not 0 <= start < len(data):
        return None
    for k in range(SFX_DISPATCH_SCAN):
        i = start + k
        if i + 7 > len(data):
            break
        if (data[i] != 0xC9 or data[i + 2] != 0xB0
                or data[i + 3] != 0x03 or data[i + 4] != 0x4C):
            continue
        n = data[i + 1]
        if n < 1:
            continue        # "no subtune is music" is not a reading worth having
        # The music init has to be somewhere this file can reach; a dispatch
        # whose JMP lands outside the image is not the shape it looks like.
        target = sid.to_offset(data[i + 5] | data[i + 6] << 8)
        if not 0 <= target < len(data):
            continue
        return n
    return None


# --- Multi-player files -----------------------------------------------------
#
# Two corpus files are COMPILATIONS: several separately assembled players in
# one image, with a dispatch at the PSID init and play addresses choosing
# between them by subtune number. Every signature chain takes the FIRST match
# in the file, so on such a file the tables read are the first player's
# whatever `startSong` says, and the other players' tables are never read at
# all. The two spell the dispatch differently:
#
# 5_Title_Tunes, init $0B10 / play $0B40 -- a CMP/BNE/JSR ladder, one rung a
# subtune, the play ladder's rungs naming five play routines in ascending
# order ($0C06 $18A3 $1FFC $283C $315F) and the init ladder's five init
# routines ($1850 $1FA9 $280C $310C $38CF), each sitting inside the range its
# play routine opens:
#
#     0B10  8D 6F 0B  STA $0B6F        ; the subtune, kept for the play ladder
#     0B13  C9 00     CMP #$00
#     0B15  D0 04     BNE $0B1B        ; next rung
#     0B17  20 50 18  JSR $1850        ; this subtune's player
#     0B1A  60        RTS
#     0B1B  C9 01     CMP #$01 ...     ; (rung 2 pads with three NOPs)
#     0B36  C9 04 / D0 DD              ; the last rung's BNE goes BACK
#
# Commodore_64_Music_Examples, init $087C -- a pointer PAIR the subtune
# number indexes, written over a JSR's operand: `ADC #$0F / TAX / LDA
# $08EC,X / STA $0878 / LDA $08D8,X / STA $0879 / RTS`. The tables abut
# (HI at $08D8, LO at $08EC, 20 entries each); entries 0-14 are the fifteen
# subtunes' init routines, entries 15-19 the five play routines, and the
# `ADC` operand is the split. Init n therefore belongs to whichever player's
# code range contains it, which is how the eleven inits that share the last
# player are assigned to it here.
#
# `find_players` reads either spelling as "this file carries N players", one
# per distinct play routine in ascending address order, and runs the four
# table chains again with `find` anchored to player k's range -- from its
# play routine up to the next player's, the last running to the end of the
# file. `detect()`'s own reading is untouched: it stays the first player's,
# and the file's subtune 0 converts from it exactly as before. Players 1..N-1
# are converted by `convert` from a `player_view` each -- the file with every
# byte outside that player's window zeroed -- and appended as subtunes
# (`goatwriter.append_song`); see `convert._append_players` for the gates.
#
# The census is pinned in tests/test_multi_player.py: exactly those two files
# carry a dispatch, five players each, and no single-player file matches
# either spelling.

LADDER_MIN_RUNGS = 2


@dataclass(frozen=True)
class PlayerDispatch:
    kind: str                            # "ladder" or "table"
    inits: Tuple[Tuple[int, int], ...]   # (subtune, init address)
    plays: Tuple[Tuple[int, int], ...]   # (subtune or player, play address)


@dataclass(frozen=True)
class PlayerTables:
    """One player of a multi-player file, and the tables read from its range.

    Addresses are C64 addresses (what the player's own operands name);
    `start`/`end` are the file-offset window the chains were anchored to.
    `instr_used`/`pattern_used` are the counts `detect()` would have taken.
    """
    index: int
    play: int
    inits: Tuple[int, ...]
    subtunes: Tuple[int, ...]
    start: int
    end: int
    instr_addr: int = -1
    instr_used: int = -1
    track_lo_addr: int = -1
    track_hi_addr: int = -1
    track_selector: bool = False
    pattern_lo_addr: int = -1
    pattern_hi_addr: int = -1
    pattern_used: int = -1


def _windowed_search(data: bytes, lo: int, hi: int) -> Callable[[str], int]:
    """`search_file` over `data[lo:hi]`, returning file offsets.

    With `lo == 0` this IS `search_file(data, pattern)`: same start, same
    first-match rule, same never-tests-offset-0 quirk. A window starting past
    0 is searched from `lo - 1` so that `lo` itself is the first offset tried.
    """
    base = max(lo - 1, 0)
    view = data[base:hi]

    def search(pattern: str) -> int:
        i = search_file(view, pattern)
        return base + i if i >= 1 else -1
    return search


def _read_ladder(sid: SidFile, addr: int) -> Optional[Tuple[Tuple[int, int], ...]]:
    """`[STA/LDA abs] (CMP #n / BNE / [NOP...] / JSR abs / RTS)+` at `addr`."""
    data = sid.data
    p = sid.to_offset(addr)
    if not 0 <= p < len(data):
        return None
    if data[p] in (0x8D, 0xAD):          # STA var / LDA var
        p += 3
    rungs = []
    seen = set()
    while p + 8 <= len(data) and data[p] == 0xC9 and data[p + 2] == 0xD0:
        n, rr = data[p + 1], data[p + 3]
        q = p + 4
        while q < len(data) and data[q] == 0xEA:
            q += 1
        if q + 4 > len(data) or data[q] != 0x20 or data[q + 3] != 0x60:
            break
        target = _addr16(data, q + 1, q + 2)
        if n in seen or not 0 <= sid.to_offset(target) < len(data):
            break
        rungs.append((n, target))
        seen.add(n)
        nxt = q + 4
        # A forward BNE has to land on the next rung, or this is not a
        # ladder but a coincidence; the last rung's may go anywhere.
        if rr < 0x80 and p + 4 + rr != nxt:
            break
        p = nxt
    if len(rungs) < LADDER_MIN_RUNGS:
        return None
    return tuple(rungs)


# `ADC #split / TAX / LDA lo,X / STA jsr+1 / LDA hi,X / STA jsr+2 / RTS`
TABLE_DISPATCH_SHAPE = "69 ?? AA BD ?? ?? 8D ?? ?? BD ?? ?? 8D ?? ?? 60"
TABLE_DISPATCH_MAX = 64


def _read_table_dispatch(sid: SidFile) -> Optional[PlayerDispatch]:
    data = sid.data
    for i in _search_all(data, TABLE_DISPATCH_SHAPE):
        split = data[i + 1]
        t1, t2 = _addr16(data, i + 7, i + 8), _addr16(data, i + 13, i + 14)
        first, second = _addr16(data, i + 4, i + 5), _addr16(data, i + 10, i + 11)
        if t2 == t1 + 1:
            jsr, lo, hi = t1 - 1, first, second
        elif t1 == t2 + 1:
            jsr, lo, hi = t2 - 1, second, first
        else:
            continue
        j = sid.to_offset(jsr)
        if not (0 <= j < len(data) and data[j] == 0x20):
            continue          # the stores do not patch a JSR's operand
        count = abs(lo - hi)
        if not 0 < count <= TABLE_DISPATCH_MAX or split >= count:
            continue
        lo_off, hi_off = sid.to_offset(lo), sid.to_offset(hi)
        if not (0 <= lo_off and lo_off + count <= len(data)
                and 0 <= hi_off and hi_off + count <= len(data)):
            continue
        entries = [data[lo_off + k] | data[hi_off + k] << 8 for k in range(count)]
        if not all(0 <= sid.to_offset(a) < len(data) for a in entries):
            continue
        return PlayerDispatch(
            "table",
            tuple((n, entries[n]) for n in range(split)),
            tuple((k, entries[split + k]) for k in range(count - split)))
    return None


def find_player_dispatch(sid: SidFile) -> Optional[PlayerDispatch]:
    """The init/play dispatch of a multi-player file, or None.

    Silent on every single-player file: the ladder has to parse at BOTH the
    init and the play address, and the table spelling has to patch a JSR.
    """
    init = _read_ladder(sid, sid.init_addr)
    play = _read_ladder(sid, sid.play_addr)
    if init and play:
        return PlayerDispatch("ladder", init, play)
    return _read_table_dispatch(sid)


def find_players(sid: SidFile, det: Detection) -> Tuple[PlayerTables, ...]:
    """Every player a multi-player file's dispatch names, with its tables.

    Player k's range runs from its play routine to the next player's (the
    last to the end of the file); the four table chains are re-run with
    `find` anchored to it. `det` supplies the record stride and nothing else.
    """
    disp = find_player_dispatch(sid)
    if disp is None:
        return ()
    data = sid.data
    plays = sorted({a for _, a in disp.plays})
    if len(plays) < 2:
        return ()
    bounds = [sid.to_offset(a) for a in plays] + [len(data)]
    out = []
    for k, play in enumerate(plays):
        start, end = bounds[k], bounds[k + 1]
        inits = tuple(a for _, a in disp.inits if start <= sid.to_offset(a) < end)
        subtunes = tuple(n for n, a in disp.inits
                         if start <= sid.to_offset(a) < end)
        pdet = Detection()
        pdet.instr_stride = det.instr_stride
        search = _windowed_search(data, start, end)
        _locate_tables(sid, pdet, _silent, search, search, digi=False)

        def addr(off: int) -> int:
            return sid.to_address(off) if off >= 0 else -1
        out.append(PlayerTables(
            k, play, inits, subtunes, start, end,
            instr_addr=addr(pdet.instr_start), instr_used=pdet.instr_used,
            track_lo_addr=addr(pdet.track_lo), track_hi_addr=addr(pdet.track_hi),
            track_selector=pdet.track_selector,
            pattern_lo_addr=addr(pdet.pattern_lo),
            pattern_hi_addr=addr(pdet.pattern_hi),
            pattern_used=pdet.pattern_used))
    return tuple(out)


def read_init_call(sid: SidFile, init: int) -> Optional[Tuple[int, int]]:
    """`[NOP...] LDA #n / JSR entry` at `init`, as (n, entry), or None.

    Every 5_Title_Tunes rung lands on this shape -- $1FA9 is `EA / A9 00 /
    20 9D 18 / A9 0F / 8D 18 D4 / 60` -- so the player is entered at `entry`
    with A = n, whatever subtune number the dispatch was called with. `entry`
    is the player's own `JMP init / JMP stop` pair, six bytes BELOW its play
    routine ($189D against $18A3), which is why a window opening at the play
    routine would cut the player's first instructions off.
    """
    data = sid.data
    p = sid.to_offset(init)
    if not 0 <= p < len(data):
        return None
    while p < len(data) and data[p] == 0xEA:
        p += 1
    if p + 5 > len(data) or data[p] != 0xA9 or data[p + 2] != 0x20:
        return None
    entry = _addr16(data, p + 3, p + 4)
    if not 0 <= sid.to_offset(entry) < len(data):
        return None
    return data[p + 1], entry


@dataclass
class PlayerView(SidFile):
    """One player of a compilation, as a single-player file of its own.

    The image is the compilation's with every byte outside the player's window
    zeroed, so that every first-match probe in `detect()` -- not only the four
    table chains `find_players` anchors -- reads THIS player's code. The
    header is the player's: its init routine and play routine, one subtune.

    `pack_multiplier` is the compilation's `gt2reloc -S` factor. A packed file
    has one call rate, chosen from the subtune it starts on
    (`goatwriter.pack_subtune`), so a player whose own rows want another rate
    is converted at the file's -- the same compromise a single player's
    non-starting subtunes already get (`goatwriter.file_multiplier`); a row
    of 2 calls there plays as CMD_FUNKTEMPO rather than clamping
    (`goatwriter.write_funktempo`).
    """
    pack_multiplier: int = 0
    player: int = -1


def player_view(sid: SidFile, players: Tuple[PlayerTables, ...], k: int,
                pack_multiplier: int) -> Optional[PlayerView]:
    """Player k of `players` as a `PlayerView`, or None where it cannot be cut.

    Declines unless the player owns exactly one subtune and its init is the
    `LDA #0 / JSR entry` shape: the view is a one-subtune file whose orderlist
    is read at index 0, which is only the player's real subtune when the
    original enters the player with A = 0. The window opens at the lower of
    the player's entry and its play routine and runs to the next player's
    opening (the last to the end of the file).
    """
    if not 0 <= k < len(players) or len(players[k].inits) != 1 \
            or len(players[k].subtunes) != 1:
        return None
    opens = []
    for p in players:
        call = read_init_call(sid, p.inits[0]) if p.inits else None
        opens.append(min(sid.to_offset(p.play),
                         sid.to_offset(call[1]) if call else len(sid.data)))
    call = read_init_call(sid, players[k].inits[0])
    if call is None or call[0] != 0:
        return None
    lo = opens[k]
    hi = opens[k + 1] if k + 1 < len(opens) else len(sid.data)
    if not HLEN - 1 <= lo < hi <= len(sid.data):
        return None
    image = bytearray(len(sid.data))
    image[:HLEN - 1] = sid.data[:HLEN - 1]
    image[lo:hi] = sid.data[lo:hi]
    n = players[k].subtunes[0]
    fields = {f: getattr(sid, f) for f in SidFile.__dataclass_fields__}
    fields.update(data=bytes(image), init_addr=players[k].inits[0],
                  play_addr=players[k].play, subtunes=1, start_song=1,
                  speed=(sid.speed >> min(n, 31)) & 1)
    return PlayerView(**fields, pack_multiplier=pack_multiplier, player=k)


def _silent(_msg: str) -> None:
    pass


def _locate_tables(sid: SidFile, det: Detection, log: Logger,
                   find: Callable[[str], int], search: Callable[[str], int],
                   digi: bool) -> None:
    """The instrument, orderlist, selector and pattern-table chains.

    `find` and `search` are `detect()`'s: the first records a match as player
    code, the second does not. Both may be anchored to a window of the file,
    which is how one player of a multi-player file is read without the chain
    taking the first copy's tables (`find_players`).
    """
    data = sid.data

    # --- Instruments ---------------------------------------------------
    # Every signature in this chain fingerprints the *store* into the SID:
    # `LDA record,X / STA $D40x,Y`. That is what makes them fail on a player
    # which reaches the SID through subroutines instead -- Phantoms of the
    # Asteroid writes its five instrument bytes with `JSR $F04E/$F056/$F066/
    # $F06E` and matches none of them, so it converted with zero instruments
    # and played silence. INSTRUMENT_INDEX_SHAPE below fingerprints the *load*
    # instead, which is common to both.
    idx = _find_instrument_index(sid, det, log, search)
    shape_used = "BD ?? ?? 99 02 D4 48 BD ?? ?? 99 03 D4"    # Chimera
    i = find(shape_used)
    if i <= -1:
        shape_used = "BD ?? ?? 99 02 D4 BD ?? ?? 99 03 D4"   # ACE2
        i = find(shape_used)
    if i <= -1:
        shape_used = "BD ?? ?? 99 ?? ?? 48 BD ?? ?? 99 ?? ?? 48"   # IK+
        i = find(shape_used)
    addr = -1
    if i > -1:
        addr = _addr16(data, i + 1, i + 2)
        # **A file can carry two copies of the player.** Powerplay Hockey has
        # one at $36xx driving nine short game cues and another at $43F0
        # driving the tune the PSID header starts on, the same code at a
        # different base -- and the chain above takes whichever match comes
        # first in the file, which is the cue engine's. Its orderlist and
        # pattern signatures matched the *other* copy, so the conversion
        # played the right notes through the wrong instruments: `adsr` 0%,
        # not one envelope pair shared with the original, and the four
        # columns keyed by instrument (`onset`, `nrun`, `hold`, `tail`) all
        # unmeasurable.
        #
        # So where the same signature matches more than once, take the table
        # nearest the pattern pointers -- the rule `find_song_speeds` already
        # uses to pick between several speed gates, in the other direction.
        # A single-match file cannot move.
        near = _nearest_table(data, shape_used, det.pattern_lo, sid)
        if near >= 0 and near != addr:
            log(f"Found Instruments at....: ${near:X} (nearest the patterns; "
                f"${addr:X} belongs to another copy of the player)")
            addr = near
        else:
            log(f"Found Instruments at....: ${addr:X}")
    elif idx >= 0:
        # Last, and only consulted once every store-shaped signature has
        # failed, so it can rescue a file that finds nothing and can never
        # move one that already reads correctly. Corpus-wide the shape is
        # present in 70 files and names the same address the chain above
        # already found in 68 of them; the two it does not are the digi
        # engine, which has its own detection path and never reaches here.
        addr = _addr16(data, idx + 11, idx + 12) - 2
        log(f"Found Instruments at....: ${addr:X} (via the index load)")
    if addr < 0:
        log("*** CAN'T FIND INSTRUMENTS ***")
    else:
        det.instr_start = sid.to_offset(addr)
        if not _base_ok("INSTRUMENTS", det.instr_start, len(data), log):
            # instr_used stays 0, not -1: goatwriter always emits the "Clear
            # Voice" record, so -1 would write a count byte of 0 that disagrees
            # with the record that follows it.
            det.instr_start, det.instr_used = -1, 0
        instr_used = _count_instruments(data, det.instr_start,
                                        det.instr_stride, log)
        det.instr_used = instr_used
        log(f"Instruments used........: ${instr_used:X}")
        if det.instr_start >= 0:
            _span_warn("INSTRUMENT", det.instr_start,
                       instr_used * det.instr_stride, len(data), log)
        _reconcile_instrument_index(sid, det, log, idx)
        _find_zp_start_instrument(sid, det, log)

    # --- Tracks / subsongs ----------------------------------------------
    if digi:
        i = -2      # tables already known; skip the classic chain and its log
    else:
        det.track_voices = 3
        so = 3
        i = find("D0 ?? BD ?? ?? 85 ?? BD ?? ?? 85 ?? DE ?? ?? 30 ?? 4C")       # IK+ / Warhawk
    if i == -1:
        i = find("D0 ?? BD ?? ?? 85 ?? BD ?? ?? 85 ?? D6 ?? 30 ?? 4C")         # Mega Apocalypse
    if i == -1:
        i = find("D0 ?? BD ?? ?? 85 ?? BD ?? ?? 85 ?? E0 ?? D0 ?? CE")         # Ricochet
    if i == -1:
        i = find("8E ?? ?? A8 BD ?? ?? 85 ?? BD ?? ?? 85 ?? BD ?? ?? F0")      # Hollywood or bust
        so = 5
    if i == -1:
        i = find("8D ?? ?? A8 BD ?? ?? 85 ?? BD ?? ?? 85 ?? DE ?? ?? 30")      # Harvey Smith Show Jumper
        so = 5
    i2 = i
    if i == -2:
        pass                       # digi engine: already located above
    elif i <= -1:
        log("*** CAN'T FIND TRACKS/SUBSONGS ***")
    else:
        addr = _addr16(data, i + so, i + so + 1)
        log(f"Found Tracks LO at......: ${addr:X}")
        det.track_lo = sid.to_offset(addr)
        i = i2
        addr = _addr16(data, i + so + 5, i + so + 6)
        log(f"Found Tracks HI at......: ${addr:X}")
        det.track_hi = sid.to_offset(addr)
        if not (_base_ok("TRACKS LO", det.track_lo, len(data), log)
                and _base_ok("TRACKS HI", det.track_hi, len(data), log)):
            det.track_lo = det.track_hi = -1

    # --- Track selector ---------------------------------------------------
    det.track_selector = False
    so = 6
    # Not consulted for the digi engine: its orderlist table was located from
    # its own signature and is interleaved, whereas a selector match rewrites
    # track_lo/track_hi assuming the classic separate-table layout. Powerplay
    # Hockey matches a selector signature and had its perfectly good digi
    # tables ($4BA4/$4BC3/$4BE2) replaced by one that resolves nowhere.
    i = -1 if digi else find("18 6D ?? ?? AA BD ?? ?? 99 ?? ?? E8 C8 C0 06")  # Rasputin
    if i <= -1 and not digi:
        i = find("8A 0A 0A AA BD ?? ?? 99 ?? ?? E8 C8 C0 04")  # Human Race
        if i >= 1:
            so = 5
            det.track_voices = 2
            log("'Human Race' player (2 voices) detected.")
    if i <= -1 and not digi:
        # The same selector with a zero-page scratch byte. The Rasputin
        # signature above opens on `CLC / ADC $abs / TAX`, which encodes an
        # *addressing mode* -- `18 6D lo hi AA`. Three files spell the same
        # arithmetic `ASL / STA $zp / ASL / CLC / ADC $zp / TAX`
        # (`8A 0A 85 BA 0A 18 65 BA AA`, Samantha Fox $7D2C) and one of those
        # puts four more instructions between the ADC and the load
        # (Action Biker $C29F: `LDY #$01 / TAX / BEQ +2 / LDY #$02 /
        # STY $C3F2 / LDY #$00`). None of them matched, so all three read the
        # *destination* of the copy -- a six-byte scratch buffer holding
        # whatever subtune the ripper last inited -- as the table itself, and
        # every subtune came out shifted by one entry with the ripper's
        # snapshot standing in for subtune 0.
        #
        # What is invariant across all four spellings is the copy loop the
        # arithmetic feeds: `LDA table,X / STA scratch,Y / INX / INY /
        # CPY #$06 / BNE -12`. Anchoring there rather than on the arithmetic
        # is what makes the signature independent of the addressing mode.
        # Consulted last, so it can only rescue a file the shapes above did
        # not read: over the corpus it matches 40 files, 37 of which the
        # Rasputin shape already matched, and it names the identical address
        # in every one of those 37 (plus Commando's $56FF).
        i = find("BD ?? ?? 99 ?? ?? E8 C8 C0 06 D0 F4")  # Samantha Fox / Spellbound / Action Biker
        if i >= 1:
            so = 1
    if i <= -1:
        pass  # no music selector found, might not be needed
    else:
        det.track_selector = True
        addr = _addr16(data, i + so, i + so + 1)
        log(f"Found Music selector....: ${addr:X}")
        selector = sid.to_offset(addr)
        # The selector overwrites whatever the subsong pass found, so validate
        # before clobbering it -- a bogus selector must not discard a good pair.
        if _base_ok("MUSIC SELECTOR", selector, len(data), log):
            det.track_lo = selector
            det.track_hi = selector + det.track_voices
        else:
            det.track_selector = False

    # --- Pattern table ---------------------------------------------------
    so = 11
    i = -2 if digi else find(
        "9D ?? ?? 4C ?? ?? 4C ?? ?? A8 B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? A9 ?? 9D")       # LastV8
    if i == -1:
        i = find("9D ?? ?? 4C ?? ?? A8 B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? A9 ?? 9D")  # Delta
        so = 8
    if i == -1:
        i = find("4C ?? ?? 4C ?? ?? A8 B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? BC ?? ?? A9")  # Battle of Britain
        so = 8
    if i == -1:
        i = find("4C ?? ?? 4C ?? ?? A8 B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? A9 ?? 95")  # Samantha Fox
        so = 8
    if i == -1:
        i = find("20 ?? ?? 4C ?? ?? A8 B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? A9 ?? 9D")  # SaboteurII
        so = 8
    if i == -1:
        i = find("4C ?? ?? A8 B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? A9 ?? 95")  # Mega Apocalypse
        so = 5
    if i == -1:
        # Delta (Mix-E-Load loader). Mega Apocalypse's shape exactly, except
        # that it clears its per-voice state with STA abs,X rather than
        # STA zp,X -- `9D` where that one has `95`. $C0CA:
        #     C0CA  4C 9D C0  JMP $C09D     ; back to the orderlist read
        #     C0CD  A8        TAY
        #     C0CE  B9 6E C7  LDA $C76E,Y   ; pattern lo
        #     C0D3  B9 96 C7  LDA $C796,Y   ; pattern hi
        #     C0D8  A9 00     LDA #$00
        #     C0DA  9D 68 C5  STA $C568,X
        # Last in the chain, so it can only speak for a file every other
        # signature has already declined.
        i = find("4C ?? ?? A8 B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? A9 ?? 9D")  # Delta loader
        so = 5
    if i == -2:
        pass                       # digi engine: already located above
    elif i <= -1:
        log("*** CAN'T FIND PATTERN ***")
    else:
        i2 = i
        addr = _addr16(data, i + so, i + so + 1)
        log(f"Found Pattern LO at.....: ${addr:X}")
        det.pattern_lo = sid.to_offset(addr)
        i = i2
        addr = _addr16(data, i + so + 5, i + so + 6)
        log(f"Found Pattern HI at.....: ${addr:X}")
        det.pattern_hi = sid.to_offset(addr)
        det.pattern_used = (det.pattern_hi - det.pattern_lo) - 1
        log(f"Pattern used............: ${det.pattern_used:X}")
        if not (_base_ok("PATTERN LO", det.pattern_lo, len(data), log)
                and _base_ok("PATTERN HI", det.pattern_hi, len(data), log)):
            det.pattern_lo = det.pattern_hi = -1
            det.pattern_used = -1
        elif det.pattern_used < 0:
            # The count is the gap between the LO and HI tables, so HI landing
            # below LO means the pair is not a real table pair at all.
            log(f"*** PATTERN COUNT NEGATIVE ({det.pattern_used}), "
                "HI TABLE PRECEDES LO -- NOT A VALID TABLE PAIR ***")
            det.pattern_lo = det.pattern_hi = -1
            det.pattern_used = -1
        else:
            _span_warn("PATTERN LO", det.pattern_lo, det.pattern_used, len(data), log)
            _span_warn("PATTERN HI", det.pattern_hi, det.pattern_used, len(data), log)


def detect(sid: SidFile, log: Logger, engine: int = 0) -> Detection:
    """Read one player's tables out of `sid`.

    `engine` selects *which* player, for a file that carries more than one.
    0 is the one the PSID header's `startSong` plays and the only one anything
    here converts by default; 1 is "not the digi engine", which is what
    separates the two copies in the only corpus file where they differ (see
    § 7.kkkkk). On a file with a single classic player the two are identical
    by construction -- `_detect_digi` returns False either way -- so the
    option can only ever change a file that has something else to find.
    """
    data = sid.data
    det = Detection()
    search = _windowed_search(data, 0, len(data))

    def find(pattern: str) -> int:
        i = search(pattern)
        if i >= 1:
            # A successful match IS player code -- that is the premise the
            # whole detection method rests on -- so remember where it was.
            det.code_spans.append((i, len(pattern.split())))
        return i

    # Probed before anything else: it sets the instrument record size the
    # instrument pass below depends on, and its tables are read from their own
    # signatures rather than the classic chains.
    #
    # `engine` is asked here because this one probe is what forks the whole
    # rest of the function: every chain below is guarded on `digi`, so
    # declining it runs the classic chains over the same file and they find
    # the other player unaided. Powerplay Hockey's nine cues need no new
    # signature at all -- tracks $3C60/$3C63, selector $3C66, patterns
    # $3C9C/$3CBB and instruments $3BA0 all fall out of chains that were
    # already there and were simply never reached (§ 7.kkkkk).
    digi = False if engine else _detect_digi(sid, det, log)

    # The four table chains, in a function so that a multi-player file can
    # run them again with `find` anchored to one player's code range -- see
    # `find_players`. Verbatim the chains that sat here; the corpus byte-hash
    # is what pins the move.
    counted_at_stride = det.instr_stride
    _locate_tables(sid, det, log, find, search, digi)

    # --- Interleaved tables, classic grammar (last resort) -----------------
    # Only where the classic chains found neither table, so it cannot disturb
    # the nine converting files whose players share these two signatures.
    # `not engine` as well as `not digi`: `engine=1` DECLINES the
    # interleaved-table engine deliberately, and `digi` is False for that
    # reason rather than because the file is not one. Without this the eight
    # digi-only files fall through to here and get interleaved tables under
    # the classic grammar -- a plausible wrong song, which is exactly what
    # tests/test_engine.py's digi-only case exists to refuse. It caught this.
    if not engine and not digi and (det.track_lo <= 0 or det.pattern_lo <= 0):
        if _detect_interleaved_classic(sid, det, log):
            log("Interleaved tables......: classic grammar, "
                f"{det.track_voices} voices")

    # **THE INSTRUMENT COUNT IS RE-TAKEN HERE, BECAUSE THE WALK ABOVE RAN
    # BEFORE THE STRIDE WAS KNOWN.** `_detect_digi` runs at the top of this
    # function and sets `instr_stride = 16` before the instrument chain, so its
    # nine files count correctly -- but `_detect_interleaved_classic` is the
    # LAST RESORT and sets the same 16 down here, hundreds of lines after the
    # count. So every one of its six files counted a 16-byte table at a stride
    # of 8, and the comment beside that assignment already says what a stride
    # of 8 does to this dialect ("with a stride of 8 every record after the
    # first is read from the middle of its predecessor"). The record READING
    # was fixed in 2ebf1a4; the COUNT was never re-taken.
    #
    # It is not cosmetic in either direction. A Goattracker instrument number
    # past the end of the table sounds NOTHING, and an over-count writes
    # records out of whatever follows the table. Measured at 64c795b, before
    # this re-take (counted / at stride 16 / notes naming a record past the
    # table):
    #
    #     Go_Go_Dash         3 / 18 / 1768 of 2456 notes, i.e. 72%
    #     Radio_ACE          9 / 17 /  529
    #     Lakers_vs_Celtics 13 / 17 /   85
    #     Lion_Heart        27 / 17 /    0  (over-counts by ten)
    #     Pacific_Coast     25 / 18 /    0  (over-counts)
    #     Sun_Never_Shines  11 / 18 /    0  (under, never reached)
    #
    # Go_Go_Dash's 72% is the whole of its 36% melody: `--diagnose` reads its
    # voice 2 as "absent: the original plays 175 attacks, we play none", and
    # 718 of that voice's 719 notes name a dangling instrument.
    #
    # Gated on the stride having CHANGED rather than run unconditionally, so
    # the nine digi files and every classic file are provably untouched: the
    # re-take cannot fire where the walk already used the final value.
    if det.instr_start >= 0 and det.instr_stride != counted_at_stride:
        was = det.instr_used
        det.instr_used = _count_instruments(data, det.instr_start,
                                           det.instr_stride, log)
        log(f"Instruments recounted...: ${det.instr_used:X} at stride "
            f"{det.instr_stride} (${was:X} was counted at "
            f"{counted_at_stride}, before the dialect was known)")

    # --- Player (track-read) version ---------------------------------------
    det.read_track_version = 0xFF
    i = find("BC ?? ?? B1 ?? C9 FF F0 ?? C9 FE")
    if i >= 1:
        det.read_track_version = 0        # Warhawk...
    if i <= -1:
        i = find("BC ?? ?? B1 ?? C9 FE D0 ?? 4C ?? ?? C9 FF")
        if i >= 1:
            det.read_track_version = 1    # Last V8...
    if i <= -1:
        i = find("BC ?? ?? B1 ?? 10 ?? C9 FF F0 ?? C9 FE F0")
        if i >= 1:
            det.read_track_version = 2    # Auf Wiedersehen Monty...
            # The `10 rr` is BPL: bytes >= $80 are commands, not pattern
            # numbers. Two sub-variants share this signature, told apart by the
            # first instruction on that path -- the byte right after the match:
            #   $29  AND #$7F   the command byte's own low 7 bits are the value
            #   $C8  INY        the value is the *next* byte (2 bytes consumed)
            # Corpus-wide, 13 of 14 version-2 players use the AND form; only
            # Auf Wiedersehen Monty itself uses the INY form.
            if i + 15 < len(data):
                det.transpose_operand = data[i + 15] == 0xC8
    if i <= -1:
        i = find("B4 ?? B1 ?? C9 FF F0 ?? C9 FE D0")
        if i >= 1:
            det.read_track_version = 3    # Samantha Fox Strip Poker...
    if i <= -1:
        i = find("BC ?? ?? B1 ?? 10 ?? A9 ?? 9D ?? ?? 9D ?? ?? 9D")
        if i >= 1:
            det.read_track_version = 4    # ACE 2...
    if i <= -1:
        i = find("BC ?? ?? B1 ?? C9 FF D0 ?? A9 ?? 9D ?? ?? 9D ?? ?? 9D")
        if i >= 1:
            det.read_track_version = 5    # Battle of Britain...
    if i <= -1:
        i = find("B4 ?? B1 ?? 10 ?? C9 FF F0 ?? 29 7F")
        if i >= 1:
            det.read_track_version = 6    # Mega Apocalypse
    if i <= -1:
        i = find("BC ?? ?? B1 ?? 10 ?? C9 FF F0 ?? 29 7F")
        if i >= 1:
            det.read_track_version = 7    # IK+
    if i <= -1:
        # Chain Reaction: version 0's shape with $FE where it expects $FF, and
        # no second marker -- the tune can only loop, never stop. Last in the
        # chain, so it speaks only for a file every earlier signature declined;
        # it matches this file and no other in the corpus.
        i = find("BC ?? ?? B1 ?? C9 FE F0 ?? C9 FE D0")
        if i >= 1:
            det.read_track_version = 9    # Chain Reaction
    # --- Pattern grammar ----------------------------------------------------
    # Probed after the tables, which the classic chains locate correctly for
    # this engine too -- only the bytes inside a pattern are read differently.
    if not digi:
        _detect_cmdtable(sid, det, log)

    # --- Pattern note byte: is bit 7 part of the note? ----------------------
    # Commando $50ED reads the note and indexes the frequency table with it
    # directly:
    #     INY / LDA (patt),Y / STA note,X / ASL / TAY
    # Delta $BEFF, Sanxion $B11C, W.A.R. $E536 and Zoolook $411D keep the raw
    # byte in a scratch cell and mask it first:
    #     INY / LDA (patt),Y / STA flag / AND #$7F / STA note,X / ASL / TAY
    # and the saved bit 7 is tested a few instructions later ($BF31 `LDA
    # $C33D` / `BMI`) to skip the pulse-width and ADSR writes -- i.e. it is a
    # legato marker, and the low seven bits are the note.
    #
    # h2g clamped the whole byte to $5C ("if note >= 0x5C: note = 0x5C"), so
    # in these 14 files every flagged note collapsed onto the top note of the
    # range. Delta's pattern $01 is `01 B4 01 B2 01 B4 01 AF 01 AD 01 AF FF`,
    # whose notes siddump confirms the player plays as absolute $B4 $B2 $B4
    # $AF $AD $AF -- all six were emitted as one repeated $BC.
    if find("C8 B1 ?? 8D ?? ?? 29 7F 9D ?? ?? 0A A8") >= 1:
        det.note_flag = True
    # THE SAME IDIOM WITH A TRANSPOSE SPLICED IN, and it is a fallback for the
    # reason `find_relocation` and `INSTRUMENT_INDEX_SHAPE` are: consulted only
    # where the shape above found nothing, so it can rescue a file that reads
    # its notes wrongly and can never disturb one that already reads them
    # right. Auf Wiedersehen Monty ($E5A7) masks the flag and then adds the
    # voice's own transpose before storing:
    #
    #     C8         INY
    #     B1 04      LDA (patt),Y
    #     8D 2D EB   STA flag          ; the raw byte, bit 7 included
    #     29 7F      AND #$7F          ; the note is the low seven bits
    #     18         CLC               ; <-- four bytes the shape above
    #     7D 81 EB   ADC transpose,X   ; <-- does not allow for
    #     9D 27 E9   STA note,X
    #     0A A8      ASL / TAY         ; index the frequency table
    #
    # Without it the whole byte was taken as the note, and every one of the 155
    # flagged notes in that file -- raw $90-$CD, all with bit 7 set -- clamped
    # onto $5C and came out as a single repeated G#7, the top of Goattracker's
    # range. A listener reported it as a high-pitched tone on voice 3. Same
    # lesson as SPEED_GATE_IMM: two spellings of one idiom differ by an
    # instruction, and matching neither is indistinguishable from the player
    # not having the feature.
    elif find("C8 B1 ?? 8D ?? ?? 29 7F 18 7D ?? ?? 9D ?? ?? 0A A8") >= 1:
        det.note_flag = True

    # Delta's orderlist carries a repeat count between pattern numbers. Its
    # *read* is version 0's shape byte for byte ($BE79: LDY $C2EC,X /
    # LDA ($A6),Y / CMP #$FF / BEQ / CMP #$FE), so the discriminator has to be
    # the advance, at the end of a pattern ($BF85):
    #     DEC $C354,X    ; repeat counter
    #     BNE  ...       ; still repeating -> replay, orderlist unmoved
    #     INC $C2EC,X    ; else step the orderlist
    #     LDY $C2EC,X / LDA ($A6),Y
    #     BMI  ...       ; $FE/$FF marker -> leave it to be read as one
    #     STA $C354,X    ; else the byte is the NEXT pattern's repeat count
    #     INC $C2EC,X    ; ...and step past it to the pattern number
    # Warhawk's equivalent ($115D) has a plain INC where this has the DEC, and
    # no second read at all. Delta is the only corpus file with the DEC form.
    if det.read_track_version == 0 and find(
            "DE ?? ?? D0 ?? FE ?? ?? BC ?? ?? B1 ?? 30 ?? 9D ?? ?? FE ?? ??") >= 1:
        det.read_track_version = 10   # Delta
    if det.read_track_version == 0xFF:
        # LAST IN THE CHAIN, and it must stay last. Version 0's shape with
        # `$FD` where the others have `$FE`: the reader ends on `$FF`, and
        # `$FD nn` is a two-byte TRANSPOSE that continues the list -- the
        # operand is stored per voice, added to a note index and bounds-checked
        # against `#$60`, the frequency table's own length (Lion_Heart $111B
        # stores it, $1275 adds it, $127E checks it).
        #
        # Gated on nothing having matched rather than on `i`, because the
        # chain above threads `i` between a signature and the sub-variant test
        # that belongs to it -- an `if i <= -1` block inserted mid-chain
        # captures the NEXT block's body. That is not hypothetical: the first
        # version of this sat between version 2's find and its
        # `transpose_operand` test, and Auf Wiedersehen Monty silently lost the
        # flag and changed bytes. Testing the resolved version instead cannot
        # do that.
        if find("BC ?? ?? B1 ?? C9 FF F0 ?? C9 FD D0") >= 1:
            det.read_track_version = 0
            det.track_fd_transpose = True
            log("Track reader............: $FF ends, $FD nn transposes")
    log(f"Player Trackread version: {det.read_track_version:X}")
    if det.transpose_operand:
        log("Track transpose form....: two-byte (value follows the command)")

    det.slide_operand = _find_slide_operand(data)
    det.slide_high_first = _find_slide_high_first(data)
    if det.slide_operand:
        log("Pattern slide form......: two-byte (16-bit step), "
            + ("operand is the HIGH half (CMP #$BF direction)"
               if det.slide_high_first else
               "operand is the low half (bit 0 direction)"))

    vib_site = _find_vibrato_site(sid, det)
    det.vibrato_offset = None if vib_site is None else vib_site[0]
    if det.vibrato_offset is not None:
        log(f"Instrument vibrato......: record +{det.vibrato_offset} "
            "(bound $78>>3, depth shift $07, note-relative)")
        det.vibrato_gate = _find_vibrato_gate(sid, vib_site[1], det)
        det.vibrato_delay_offset = _find_vibrato_delay_offset(
            sid, det, vib_site[1])
        det.vibrato_dwell = _find_vibrato_dwell(sid, vib_site[1])
        det.vibrato_shift_extra = _find_vibrato_shift_extra(sid, vib_site[1])
        vg = det.vibrato_gate
        if vg is not None:
            log(f"Vibrato gate............: {vg.form} ${vg.cell:04X},X "
                + (f"< ${vg.table:04X},Y per instrument -> still"
                   if vg.table is not None else
                   f"< {vg.gate} -> still" if vg.gate is not None else
                   f"CMP #${vg.operand:02X}, operand not read"))
    else:
        det.table_vibrato = _find_table_vibrato(sid, det)
        if det.table_vibrato is not None:
            tv = det.table_vibrato
            log(f"Instrument vibrato......: record +{tv.offset} "
                f"(LFO table $F0>>4, unit $0F x interval>>{tv.unit_shift}), "
                + ", ".join(f"len {l} peak {p}" for l, p in tv.shapes))
        else:
            det.triangle_vibrato = _find_triangle_vibrato(sid, det)
            if det.triangle_vibrato is not None:
                det.triangle_gate = _find_triangle_gate(
                    sid, search_file(data, TRIANGLE_VIBRATO_SHAPE))
                log(f"Instrument vibrato......: record +{det.triangle_vibrato} "
                    f"(shift count, global {TRIANGLE_VIBRATO_PERIOD}-call "
                    f"triangle 0..{TRIANGLE_VIBRATO_PEAK}, no vibrato below "
                    f"duration {det.triangle_gate or TRIANGLE_VIBRATO_GATE}"
                    + ("" if det.triangle_gate else ", assumed") + ")")

    det.pitch_seq = _find_pitch_seq(sid)
    if det.pitch_seq is not None:
        log(f"Effect bit $10..........: {det.pitch_seq.steps}-step pitch "
            "sequence on a global phase counter")

    det.effect_bit40 = _find_effect_bit40(sid)
    if det.effect_bit40:
        log("Effect bit $40..........: fixed attack pitch from the note table")
        det.fixed_pitch_index = _find_fixed_pitch_index(sid, det)
        if det.fixed_pitch_index >= 0:
            log(f"Effect bit $40 index....: note-index array at file "
                f"+0x{det.fixed_pitch_index:04X} (the handler's own operand)")

    det.envelope_cut = find_envelope_cut(sid)
    if det.envelope_cut:
        log("Note end................: gate off and envelope zeroed "
            "(release nibble never sounds)")

    det.pre_instrument_silence = find_pre_instrument_silence(sid)
    if det.pre_instrument_silence:
        log("Voice start.............: silence parked in the stored waveform "
            "until the first instrument")

    det.gate_hold = find_gate_hold(sid)
    if det.gate_hold:
        log("Zero-wait event.........: skips the note-end gate-off "
            "(ties into the next note)")

    det.status_continue = search_file(data, STATUS_CONTINUE_SHAPE) >= 0
    if det.status_continue:
        log("Pattern status $60.....: counter-only continue event "
            "(AND #$60 / CMP #$60 tested before the bit-6 rest)")

    det.status_bit6 = _find_status_bit6(data)
    if det.status_bit6:
        det.rest_silence_kind = _rest_silence_kind(data)
        det.rest_silences = bool(det.rest_silence_kind)
        det.rest_silence_envelope = _find_rest_silence_envelope(data)
        log("Pattern status bit 6....: skips operand and note (BIT/BVS)"
            + (" and silences the voice" if det.rest_silences else "")
            + (" (envelope pair zeroed)" if det.rest_silence_envelope else ""))

    (det.effect_rise, det.effect_arp, det.effect_drum,
     det.effect_pulse_lo, det.arp_fixed_up) = _find_effect_routines(sid, det)
    det.drum_shadow_dec = _find_drum_shadow_dec(sid, det)
    if not det.effect_drum:
        # A fallback spelling of bit $01, consulted only where Warhawk's
        # drum matched nothing.
        det.drum_fall_step = _find_drum_fall16(sid, det)
        if det.drum_fall_step:
            log(f"Effect bit $01..........: frequency falls "
                f"${det.drum_fall_step:04X} a frame from the note's second "
                f"tick, gate off (16-bit drum fall)")
    if not det.effect_drum and not det.drum_fall_step:
        det.stored_wave_fall = _find_stored_wave_fall(sid, det)
        if det.stored_wave_fall is not None:
            log(f"Effect bit $01..........: frequency high byte falls $0100 "
                f"a call from call {det.stored_wave_fall.first_call} of the "
                f"note, stored waveform kept (not a drum)")
    if not det.effect_rise:
        det.effect_fall = _find_effect_fall(sid, det)
        if det.effect_fall is not None:
            ef = det.effect_fall
            log(f"Effect bit $02..........: fall, {ef.steps} semitone(s) "
                f"every {ef.mask + 1} counter steps")
    if not det.effect_rise:
        # A fallback spelling of bit $02, consulted only where Warhawk's
        # rise matched nothing.
        det.skydive = _find_skydive(sid, det)
        if det.skydive is not None:
            sd = det.skydive
            log(f"Effect bit $02..........: skydive (notes of length "
                f">= {sd.min_length}, last {sd.last_ticks} ticks, every "
                f"other frame on ${sd.counter:04X})")
        else:
            det.note_rise = _find_note_rise(sid, det)
            if det.note_rise is not None:
                nr = det.note_rise
                log(f"Effect bit $02..........: high byte "
                    f"{'up' if nr.step > 0 else 'down'} "
                    + ("a step" if abs(nr.step) == 1
                       else f"${abs(nr.step):02X} a store")
                    + " every other "
                    f"tick of notes of length >= {nr.min_length}, on "
                    f"${nr.counter:04X}")
            det.frame_rise = _find_frame_rise(sid, det)
            if det.frame_rise:
                log("Effect bit $02..........: high byte up a step every "
                    "frame of the note")
            det.frame_fall = _find_frame_rise(sid, det, FRAME_FALL_SHAPE)
            if det.frame_fall:
                log("Effect bit $02..........: high byte down a step every "
                    "frame of the note, to zero")
    if det.effect_arp and not det.arp_fixed_up:
        det.arp_nibble_period = nibble_arp_period(sid, det)
    if any((det.effect_rise, det.effect_arp, det.effect_drum,
            det.effect_pulse_lo)):
        found = ", ".join(n for n, ok in (("drum", det.effect_drum),
                                          ("rise", det.effect_rise),
                                          ("arpeggio", det.effect_arp),
                                          ("pulse-lo", det.effect_pulse_lo))
                          if ok)
        log(f"Instrument effect byte..: {found}")

    # After the effect chain, because the log line below names the records the
    # gate is true for and that needs `effect_drum`.
    det.note_reassert_offset = _find_note_reassert(sid, det)
    if det.note_reassert_offset is not None:
        drums = [i for i in range(det.instr_used)
                 if drum_returns_to_base(sid, det, i)]
        log(f"Note re-assert..........: record +{det.note_reassert_offset} "
            "nonzero rewrites $D400/$D401 from the note table every call"
            + (", so the bit-$01 drum returns to base on record"
               + ("s " if len(drums) > 1 else " ")
               + ", ".join(str(i) for i in drums) if drums else ""))

    det.pulse_bounds, det.pulse_rate_field = _find_pulse_sweep(sid, det)
    if det.pulse_bounds >= 0:
        log(f"Pulse-width sweep.......: bounds at file +0x{det.pulse_bounds:04X}, "
            f"rate at record +{det.pulse_rate_field}")
        det.pulse_reseed_gate = _find_pulse_reseed_gate(sid)
        log("Pulse reseed gate.......: "
            + {"lda_bmi": "LDA note / BMI (validated: reseeds on bit-7-clear notes)",
               "other": "unconditional store here, gated by another test "
                        "(validated on After_8: same reseed rule)",
               "": "not matched -- reseed rule unconfirmed for this file"}
            [det.pulse_reseed_gate])

    if det.effect_pulse_lo:
        det.pulse_lo_base = _find_pulse_lo(sid, det)
        if det.pulse_lo_base >= 0:
            det.pulse_lo_fold = _pulse_lo_fold_of(sid, det)
            if not det.pulse_lo_fold:
                det.pulse_lo_skip_field = _pulse_lo_skip_field(sid, det)
                if det.pulse_lo_skip_field >= 0:
                    det.pulse_lo_carry = _pulse_lo_vib_carry(sid, det)
            log(f"Pulse-width accumulate..: state array at file "
                f"+0x{det.pulse_lo_base:04X} (+0 lo, +1 hi, +6 rate)"
                + (f", low byte ORA #${det.pulse_lo_fold:02X}"
                   if det.pulse_lo_fold else ""))

    # Consulted whatever the two above found: this engine is a *branch* of the
    # same routine as the accumulate one in 19 of its 24 files, so finding that
    # one is no reason to stop looking, and in the other five it stands alone.
    if det.pulse_bounds < 0:
        (det.pulse_tri_lo, det.pulse_tri_hi,
         det.pulse_tri_gated) = _find_pulse_tri(sid, det)
        if det.pulse_tri_hi < 0:
            # Fallback, consulted only where the absolute dialect matched
            # nothing: see PULSE_TRI_ZP_SHAPE.
            zp = _find_pulse_tri_zp(sid, det)
            if zp is None:
                # The same routine with absolute cells (Bump_Set_Spike),
                # consulted only where the zero-page spelling matched nothing.
                zp = _find_pulse_tri_absx(sid, det)
            if zp is None:
                # ... and the command-table engine's (Hollywood_or_Bust,
                # Chicken_Song), consulted only where that matched nothing.
                cmd = _find_pulse_tri_cmd(sid, det)
                if cmd is not None:
                    zp = cmd
                    det.pulse_tri_step_shift = 1
            if zp is None:
                # ... whose per-voice turnaround cells disagree
                # (Chicken_Song): global bounds are the pair most voices
                # hold, `goatwriter.pulse` overrides them per record.
                voices = _find_pulse_tri_cmd_voices(sid, det)
                if voices is not None:
                    zp, det.pulse_tri_voice_bounds = voices
                    det.pulse_tri_step_shift = 1
            if zp is not None:
                (det.pulse_tri_lo, det.pulse_tri_hi, det.pulse_tri_gated,
                 det.pulse_tri_step_mask, det.pulse_tri_delay_mask) = zp
                det.pulse_tri_per_voice = True
                if det.pulse_tri_step_shift:
                    det.pulse_tri_first_step = _pulse_tri_cmd_first_step(
                        sid, det)
            else:
                # The free-running triangle in two spellings
                # PULSE_TRI_SHAPE does not match (Mozart, Commodore_64_Music_
                # Examples): the last fallback, after every per-voice one.
                var = _find_pulse_tri_variant(sid, det)
                if var is not None:
                    (det.pulse_tri_lo, det.pulse_tri_hi, det.pulse_tri_gated,
                     det.pulse_tri_step_mask, det.pulse_tri_delay_mask) = var
        if det.pulse_tri_hi >= 0:
            log(f"Pulse-width triangle....: turns at ${det.pulse_tri_lo:X}00 "
                f"and ${det.pulse_tri_hi:X}00, rate at record +6 "
                f"(step & ${det.pulse_tri_step_mask:02X}"
                + (f" >> {det.pulse_tri_step_shift}"
                   if det.pulse_tri_step_shift else "")
                + f", "
                f"delay & ${det.pulse_tri_delay_mask:02X})"
                + (", per-voice accumulator reseeded at note"
                   if det.pulse_tri_per_voice else "")
                + (" and stepped once in the fetch call"
                   if det.pulse_tri_first_step else "")
                + ("" if det.pulse_tri_gated
                   else " -- every record, no bit $08 test"))

    # The fourth engine, a per-voice pulse PROGRAM -- see PULSE_PROG_SHAPE.
    # Consulted only where none of the three above was read.
    if (det.pulse_bounds < 0 and det.pulse_lo_base < 0
            and det.pulse_tri_hi < 0):
        det.pulse_prog_table, det.pulse_prog_count = _find_pulse_prog(sid, det)
        if det.pulse_prog_table >= 0:
            log(f"Pulse-width program.....: {det.pulse_prog_count} programs, "
                "number at record +6 (dur/delta pairs, $FE hold, $FF loop)")

    det.track_fd_ends, det.track_fe_command = _find_track_terminators(sid)
    det.track_fe_restarts_gate = (det.track_fe_command
                                  and _find_fe_gate_restart(sid))
    det.track_fd_tempo = _find_fd_tempo(sid)
    if det.track_fd_tempo >= 0:
        # `$FD a b` continues the list (see TRACK_FD_TEMPO): the terminator
        # probe above matched the `CMP #$FD` and cannot tell the two readings
        # apart, exactly as for the transpose form below.
        det.track_fd_ends = False
        log("Track reader............: $FD a b is a three-byte tempo command "
            "(speed gate, outer gate) and the list continues")
    if det.track_fd_transpose:
        # `$FD` is a two-byte TRANSPOSE in this reader, not a terminator.
        # `_find_track_terminators` looks for a `CMP #$FD` within reach of the
        # `$FF` test and cannot tell "ends the list" from "takes an operand and
        # continues", so it sets the flag on these six as well. The correction
        # has to sit HERE rather than where the version is chosen, because that
        # probe runs afterwards and would overwrite it -- which it did, and
        # tests/test_tracks.py's Knucklebusters/Rasputin/Tarzan population is
        # what caught it.
        det.track_fd_ends = False
    if det.track_fd_ends:
        log("Track reader............: $FD ends a voice's orderlist"
            + (" and $FE nn is a two-byte tempo command"
               if det.track_fe_command else "")
            + (" that restarts the outer gate's count"
               if det.track_fe_restarts_gate else ""))

    det.instr_transpose = _find_instr_transpose(sid, det)
    if det.instr_transpose >= 0:
        tbl = instr_transpose_table(data, det)
        log(f"Instrument transpose....: per-instrument note offset table at "
            f"file +0x{det.instr_transpose:04X}, {len(tbl)} bytes "
            f"({', '.join(f'{i}:+{v}' for i, v in enumerate(tbl) if v) or 'all zero'})")

    (det.effect_two_stage, det.two_stage_wave,
     det.two_stage_frames) = _find_two_stage(sid, det)
    if det.effect_two_stage:
        log("Instrument effect byte..: two-stage waveform (bit $04 is not "
            "an arpeggio in this player)")
        _bound_instruments(det, log)

    det.wave_alternate = _find_wave_alternate(sid, det)
    if det.wave_alternate >= 0:
        log("Instrument effect byte..: bit $02 alternates the waveform every "
            "frame with a second table (not the rise)")
    else:
        found = _effect_byte_address(sid, det)
        if found:
            addr, zp = found
            ld = (f"A5 {addr:02X}" if zp
                  else f"AD {addr & 0xFF:02X} {addr >> 8:02X}")
            det.wave_alternate_noise = search_file(
                sid.data, WAVE_ALT_NOISE_SHAPE.format(load=ld)) >= 1
            if det.wave_alternate_noise:
                log("Instrument effect byte..: bit $02 alternates the "
                    "waveform every frame with noise at its own control bits "
                    "(not the rise)")
                det.wave_alternate_arp = _wave_alt_arp(sid.data, ld)
                if det.wave_alternate_arp:
                    log("Instrument effect byte..: bit $04's nibble arpeggio "
                        "reads the alternation's counter: at mask $01 its "
                        "lowered note rides the record's own waveform")
        (det.voice_two_stage_alt,
         det.voice_two_stage_frames) = _find_voice_two_stage(sid, det)
        if det.voice_two_stage_alt >= 0:
            alt = sid.data[det.voice_two_stage_alt:
                           det.voice_two_stage_alt + VOICES]
            fr = sid.data[det.voice_two_stage_frames:
                          det.voice_two_stage_frames + VOICES]
            log("Instrument effect byte..: bit $02 is a two-stage attack with "
                "per-VOICE parameters -- waveform "
                + "/".join(f"${b:02X}" for b in alt)
                + " for " + "/".join(str(b) for b in fr) + " frames")

    # Bit $08's alternation of the NOTE, on the same counter and in the same
    # block family as bit $02's alternation of the waveform. Outside the
    # `else` above because it is a different bit, and unconditional on
    # `wave_alternate` because the two are separate blocks: every corpus file
    # carrying this one carries that one, but the reading does not depend on
    # it.
    # Bit $02's EOR dialect (Rasputin), after every other reading of the bit
    # because it is a fallback: `_find_wave_eor` declines wherever one of them
    # matched. Emitted by goatwriter.wave_eor -- see WAVE_EOR_SHAPE.
    det.counter_fall = _find_counter_fall(sid, det)
    if det.counter_fall is not None:
        cf = det.counter_fall
        log(f"Effect bit $02..........: counter fall -- the high byte steps "
            f"{'up' if cf.step > 0 else 'down'} on every odd frame of the "
            f"per-voice counter ${cf.counter:02X},X from a per-record "
            f"threshold (table ${cf.threshold:04X}), no stop at zero")
    det.wave_eor = _find_wave_eor(sid, det)
    if det.wave_eor is not None:
        we = det.wave_eor
        log(f"Effect bit $02..........: EOR #${we.mask:02X} into the voice's "
            f"waveform every {we.reload + 1} effect calls on a free-running "
            f"per-voice counter (${we.counter:04X}), its phase per note "
            "(goatwriter.wave_eor)")

    det.note_alternate = _find_note_alternate(sid, det)
    if det.note_alternate >= 0:
        log("Instrument effect byte..: bit $08 alternates the NOTE every "
            "frame with a fixed per-instrument one (not the pulse width)")

    # Bit $01's per-voice alternation. Outside the `else` above because it is
    # a different bit: a file can carry the bit-$02 reading and this one, and
    # Ninja carries both.
    det.voice_wave_alternate = _find_voice_wave_alternate(sid, det)
    if det.voice_wave_alternate >= 0:
        alt = sid.data[det.voice_wave_alternate:
                       det.voice_wave_alternate + VOICES]
        log("Instrument effect byte..: bit $01 alternates the waveform every "
            "call with a per-VOICE table -- "
            + "/".join(f"${b:02X}" for b in alt) + " (not the drum)")

    # Bit $04's per-voice arpeggio (Ninja $CB1E). Outside the effect-routine
    # probe because neither of its arpeggio shapes reads a table indexed by
    # voice; consulted only where both found nothing (`effect_arp` False).
    det.voice_arp_interval, det.voice_arp_mask = _find_voice_arp(sid, det)
    if det.voice_arp_interval >= 0:
        iv = sid.data[det.voice_arp_interval:det.voice_arp_interval + VOICES]
        mk = sid.data[det.voice_arp_mask:det.voice_arp_mask + VOICES]
        log("Instrument effect byte..: bit $04 is an arpeggio with per-VOICE "
            "intervals " + "/".join(f"${b:02X}" for b in iv)
            + " on frame-counter masks " + "/".join(f"${b:02X}" for b in mk))

    det.effect_bit80, det.effect_program = _find_effect_bit80(sid, det)
    if det.effect_bit80 == "sfx":
        det.sfx_pitch, det.sfx_voice, det.sfx_period = _find_sfx_drum(sid, det)
        if det.sfx_pitch >= 0:
            log(f"Instrument effect byte..: bit $80 is a fixed-pitch drum on "
                f"voice {det.sfx_voice + 1} -- noise at frequency high "
                f"${det.sfx_pitch:02X}xx"
                + (f", every {det.sfx_period} frames" if det.sfx_period
                   else "") + " (read, not written)")
        else:
            log("Instrument effect byte..: bit $80 writes voice 3 and the "
                "volume, in a shape this reader does not recognise -- not "
                "converted")
    elif det.effect_bit80 == "program":
        where = (f"file +0x{det.effect_program:04X}"
                 if det.effect_program >= 0 else "an unresolvable address")
        log(f"Instrument effect byte..: bit $80 selects a byte-code wave "
            f"program, pointers at {where} (read, not written)")
    elif det.effect_bit80 == "pitch":
        log("Instrument effect byte..: bit $80 steps the frequency from a "
            "duration/delta table (read, not written)")

    det.wave_program, det.wave_program_gate = find_wave_program(sid, det)
    if det.wave_program >= 0:
        where = (f"effect bit ${det.wave_program_gate:02X}"
                 if det.wave_program_gate else "an unrecognised gate")
        log(f"Instrument wave program.: byte-code, pointers at file "
            f"+0x{det.wave_program:04X}, selected by {where} "
            f"(read, not written)")

    # The pattern pointers for preference -- the anchor `_nearest_table`
    # already uses -- with the instrument table as the fallback for a
    # detection that found one and not the other. Mirrors
    # fidelity.engine_freq_table, which re-derives this same anchor from a
    # freshly re-run detect() rather than threading it through; keeping both
    # in step is why this file's own call gets one too, not just fidelity's.
    freq_near = None
    for anchor in (det.pattern_lo, det.instr_start):
        if anchor and anchor > 0:
            freq_near = anchor
            break
    det.freq_table = find_freq_table(sid, near=freq_near)
    if det.freq_table is not None:
        ft = det.freq_table
        det.note_base = ft.shift
        if ft.shift:
            log(f"Note frequency table....: ${ft.addr:04X}, entry {ft.start} "
                f"is Goattracker's note 0 ({ft.shift:+d} semitone)")
        elif abs(ft.detune) > 0.2:
            log(f"Note frequency table....: ${ft.addr:04X}, tuned "
                f"{-100 * ft.detune:.0f} cents flat of Goattracker's")

    det.players = find_players(sid, det)
    if det.players:
        log(f"Players.................: {len(det.players)} "
            f"({find_player_dispatch(sid).kind} dispatch at init "
            f"${sid.init_addr:X} / play ${sid.play_addr:X}); instruments "
            + "/".join(f"${p.instr_addr:X}" if p.instr_addr >= 0 else "-"
                       for p in det.players)
            + ", patterns "
            + "/".join(f"${p.pattern_lo_addr:X}" if p.pattern_lo_addr >= 0
                       else "-" for p in det.players))

    det.music_subtunes = find_music_subtunes(sid)
    if det.music_subtunes is not None:
        log(f"Subtune dispatch........: init ${sid.init_addr:X} sends "
            f"${det.music_subtunes:X} subtune(s) to the music player and the "
            "rest to the sound-effect routine")

    det.filter = find_filter(sid, det)
    if det.filter is None:
        det.ilv_filter = find_ilv_filter(sid, det)
    if det.filter is not None:
        f = det.filter
        log(f"Filter..................: ${f.addr:04X}, stride "
            f"{det.instr_stride}, passband ${f.passband:02X}, "
            f"cutoff starts at ${f.cutoff:02X}"
            + (", sweep stops at bit 7" if f.clamp else "")
            + (", never reset (free-running)" if f.free_running else "")
            + (f", plus an unmodelled per-voice term at ${f.addend:04X} "
               f"(start centred by ${FILTER_ADDEND_CENTRE:02X})"
               if f.addend else ""))

    det.master_volume = find_master_volume(sid)
    det.master_fade = find_master_fade(sid)
    det.master_fade_fetch = (det.master_fade is not None
                             and master_fade_is_fetch(sid))
    det.tune_end_volume = search_file(sid.data, TUNE_END_VOLUME_SHAPE) > -1
    det.stop_zeroes_ctrl = search_file(sid.data, STOP_ZEROES_CTRL_SHAPE) > -1
    return det


# --- Filter ---------------------------------------------------------------
#
# Hubbard's filter is per instrument, in a two-byte-per-record array parallel
# to the instrument table and indexed by the same `i * instr_stride`. The
# routine that reads it is the same in every player that has it -- Deep Strike
# $C376, and 23 more files byte-for-byte apart from the operands:
#
#     C376  BD E9 C4  LDA cutoff,X      ; per-VOICE running cutoff
#     C379  18        CLC
#     C37A  79 56 C5  ADC step,Y        ; += this instrument's sweep step
#     C37D  9D E9 C4  STA cutoff,X      ; accumulate back
#     C380  8D 16 D4  STA $D416         ; cutoff HIGH byte only
#     C383  B9 55 C5  LDA resctl,Y      ; this instrument's resonance/routing
#     C386  8D 17 D4  STA $D417
#
# `resctl` is always exactly `step - 1` -- one array, byte +0 resonance and
# routing, byte +1 the signed per-frame step. That held in 24 of 24 files the
# shape matched, which is what proves the layout rather than assuming it.
#
# Y is the instrument index scaled by the record stride: the players shift it
# left three times (x8) and the one digi player that has the routine shifts
# four (x16), matching det.instr_stride in every case.
#
# Only $D416 is written -- the low three bits of cutoff at $D415 are untouched
# in 26 of the 32 filter-using files -- and Goattracker's filter table cutoff
# is likewise a single byte, so the value transfers without scaling.
# The routine is entered only when bit $20 of the instrument's status byte is
# set -- `LDA status / AND #$20 / BEQ past`. That bit is the player's own
# per-instrument filter switch, and it is the gate that matters: a file can
# carry the routine and the array and still never filter anything, which is
# what Powerplay Hockey and Wiz do. Reading the array without this test
# invents a filter for both of them.
FILTER_SHAPE = ("AD ?? ?? 29 20 F0 ?? BD ?? ?? "
                "18 79 ?? ?? 9D ?? ?? 8D 16 D4 B9 ?? ?? 8D 17 D4")

# `LDA status_array,Y / STA status` -- how that byte is loaded for the
# instrument about to be played, which names the per-instrument array.
FILTER_STATUS_SHAPE = "B9 ?? ?? 8D {lo:02X} {hi:02X}"

FILTER_ENABLE_BIT = 0x20

# `LDA #imm / STA cutoff,X` at note start: the cutoff every note begins from.
# Without it the sweep has no origin -- Goattracker would carry whatever the
# previous instrument left -- so a file whose start value cannot be read is
# left alone rather than given an invented one.
FILTER_CUTOFF_SHAPES = ("A9 ?? 9D {lo:02X} {hi:02X}", "A9 ?? 8D {lo:02X} {hi:02X}")


def _burst_cutoff_start(data: bytes, cutoff_var: int) -> int:
    """The `LDA #imm` feeding cutoff,X through a run of same-mode STAs, or -1.

    9 of the 95 corpus files (Lightforce, After_8, Rikky, Dragons_Lair_Part_II,
    Sanxion, Knucklebusters and three more) clear several per-voice arrays with
    one `LDA #imm` and a *run* of consecutive `STA arr,X` -- the cutoff
    accumulator among them -- rather than a dedicated load of its own:

        A9 00        LDA #$00
        9D EF F5     STA $F5EF,X
        9D FF F5     STA $F5FF,X
        9D 02 F6     STA $F602,X
        9D 05 F6     STA $F605,X   <- cutoff_var, the 4th STA in the run

    FILTER_CUTOFF_SHAPES only matches a `LDA #imm` immediately followed by ONE
    `STA`, so it can never see this. This walks backward from a `STA
    cutoff_var,X` (or the absolute `8D` form) through an unbroken run of
    same-opcode `STA`s to the `LDA #imm` that feeds them all -- confirmed
    identical (`LDA #$00`) on every one of the 9 files checked. Skips a `STA`
    immediately preceded by `CLC`/`ADC` -- the sweep routine's own read-modify-
    write of the accumulator, not an initialisation.
    """
    lo, hi = cutoff_var & 0xFF, cutoff_var >> 8
    for j in range(len(data) - 3):
        op = data[j]
        if op not in (0x9D, 0x8D):
            continue
        if data[j + 1] != lo or data[j + 2] != hi:
            continue
        if j >= 4 and data[j - 4] == 0x18 and data[j - 3] == 0x79:
            continue                      # CLC / ADC step,Y -- the sweep itself
        k = j
        while k - 3 >= 0 and data[k - 3] == op:
            k -= 3
        if k - 2 >= 0 and data[k - 2] == 0xA9:
            return data[k - 1]
    return -1

# `LDA #imm / STA $D418`: mode nibble (bit 4 lowpass, 5 bandpass, 6 highpass)
# plus master volume. Goattracker's filter-table left side is $80 | those same
# three bits, so the passband maps across unshifted.
FILTER_MODE_SHAPE = "A9 ?? 8D 18 D4"

# Three spellings of the same routine that the gates above refuse, each read
# out of the one file that has it and each consulted ONLY where the primary
# reading found nothing, so no file the primary path reads can move.
#
# 1. **The sweep that stops at bit 7.** Thanatos $C331 is FILTER_SHAPE with a
#    `BMI` between the load and the add:
#
#        C338  BD 7B C4  LDA cutoff,X
#        C33B  30 0A     BMI $C347        ; >= $80: no add, no $D416 write
#        C33D  18        CLC
#        C33E  79 AD C4  ADC step,Y
#        C341  9D 7B C4  STA cutoff,X
#        C344  8D 16 D4  STA $D416
#        C347  B9 AC C4  LDA resctl,Y     ; <- the BMI's target
#        C34A  8D 17 D4  STA $D417
#
#    so each note sweeps from its start ($C0D3 `LDA #$20 / STA cutoff,X`, at
#    every note fetch) until the accumulator first reads negative and then
#    holds there. The branch must land exactly on the resctl load, which is
#    what `data[i + 11] == 0x0A` tests: anything else is another routine.
FILTER_SHAPE_CLAMP = ("AD ?? ?? 29 20 F0 ?? BD ?? ?? 30 0A "
                      "18 79 ?? ?? 9D ?? ?? 8D 16 D4 B9 ?? ?? 8D 17 D4")
# 1b. **The sweep with a second term added at the chip.** Delta $C1A1 is
#     FILTER_SHAPE with an `ADC base,X` between the accumulator's store and the
#     $D416 write:
#
#        C1A8  BD 4E C3  LDA cutoff,X
#        C1AB  18        CLC
#        C1AC  79 45 C4  ADC step,Y
#        C1AF  9D 4E C3  STA cutoff,X
#        C1B2  7D 4B C3  ADC base,X       ; carry from the add above rides in
#        C1B5  8D 16 D4  STA $D416
#
#     so the chip sees `cutoff + base`, where `base,X` is a second per-voice
#     accumulator the status byte's bit 7 block steps every few frames
#     ($C1FA..$C201). Only Delta spells it (a scan of the 95 corpus files for
#     the loose `9D .. .. 7D .. .. 8D 16 D4` finds nothing else). Of its 13
#     subtunes four run a filtered instrument (indices 0, 9, 10 and 12, the
#     page `Delta_13`; `siddump -a<n> -t120` counts $D416 changes).
FILTER_SHAPE_ADDEND = ("AD ?? ?? 29 20 F0 ?? BD ?? ?? 18 79 ?? ?? 9D ?? ?? "
                       "7D ?? ?? 8D 16 D4 B9 ?? ?? 8D 17 D4")
# `base,X` steps by a record byte every few frames and wraps at 8 bits, so over
# a tune it is spread across the whole byte (Delta subtune 13: $00..$FC and
# round again every 720 frames, traced with `siddump -w` on $C34C; its mean over
# 180 s is $7B and the $D416 mean $7C). Goattracker has no per-voice second
# accumulator and a filter program restarts at every note, so the term cannot be
# carried; the sweep starts from the middle of the byte instead of the bottom.
# Measured against start $00 on Delta_13: aud .947 -> .909 (the filter sat far
# too low for most of the tune) against .947 -> .947 centred.
FILTER_ADDEND_CENTRE = 0x80
# 2. **The mode write at the player's entry.** FILTER_MODE_SHAPE takes the
#    FIRST `LDA #imm / STA $D418` in the file, and Tarzan's first is the exit
#    of its digi routine ($53C0 `LDA #$00 / STA $D418`, then `LDA $5404 / STA
#    $D011`, the PLAs and `CLI`) -- passband 0, so the file is refused. Its
#    IRQ ($4037 `JSR $550C`) enters the player at $550C, `LDA #$1F / STA
#    $D418`, directly behind the `JMP` table, which is where Thanatos
#    ($C00F, its PSID play address) and Mr_Meaner ($1012) keep theirs too.
#    Consulted only when the first match names no passband.
FILTER_MODE_ENTRY_SHAPE = "4C ?? ?? 4C ?? ?? A9 ?? 8D 18 D4"
# 3. **The accumulator nothing resets.** Sigma_Seven's `cutoff,X` ($84A1) is
#    written by the sweep's own `STA` and by nothing else in the file -- no
#    note-start load, no burst -- so it starts from its file bytes ($08 for
#    voice 0) and runs on, wrapping, across every note of a filtered record.
#    That is a reading, not a refusal: see `FilterInfo.free_running`.
# 4. **The mode write that brings its own cutoff.** Seven files (I_Ball,
#    IK_plus, Nineteen, Pandora, Star_Paws, Thundercats, Trans-Atlantic) carry
#    a one-frame voice-3 drum in the play loop, and its mode write is the
#    FIRST `LDA #imm / STA $D418` in each of them. Nineteen $946E:
#
#        946E  AD AB 96  LDA $96AB
#        9471  10 2D     BPL $94A0        ; drum off: skip the block
#        9473  AD 2A 97  LDA $972A
#        9476  C9 01     CMP #$01
#        9478  F0 10     BEQ $948A        ; its first frame
#        947A  A0 1F     LDY #$1F
#        947C  8C 18 D4  STY $D418        ; every later frame: restore
#        ...
#        948A  A9 48     LDA #$48 / STA $D40F
#        948F  A9 81     LDA #$81 / STA $D412
#        9494  A9 60     LDA #$60
#        9496  8D 16 D4  STA $D416        ; its own fixed cutoff
#        9499  A9 2F     LDA #$2F
#        949B  8D 18 D4  STA $D418        ; <- the first FILTER_MODE_SHAPE
#
#    Bandpass lasts for that one frame. The `LDY #$1F` restore in the same
#    block puts lowpass back on the next frame, and the subtune init's own
#    `LDA #$1F / STA $D418` (Nineteen $9DB3) has set it before the first
#    note. The trace agrees: on each of the seven files the original runs
#    under lowpass on 83-88% of its routed frames (-t 180, v0.5.516).
#    The instrument sweep's cutoff is its accumulator. A mode write that
#    comes with its own immediate cutoff (`LDA #imm / STA $D416` right in
#    front of it) is an effect's, not the sweep's, so `_filter_mode_write`
#    passes it over and takes the next mode write.
FILTER_EFFECT_CUTOFF_SHAPE = "A9 ?? 8D 16 D4"


def _filter_mode_write(data: bytes) -> int:
    """Offset of the `LDA #imm / STA $D418` the instrument filter runs under.

    The first FILTER_MODE_SHAPE in the file, except that one directly behind a
    fixed-cutoff write (rescue 4 above) is passed over for the next match.
    When every match is such a write, the first is kept, so no file can lose
    a passband it reads today.
    """
    first = j = search_file(data, FILTER_MODE_SHAPE)
    while j > -1 and match_at(data, j - 5, FILTER_EFFECT_CUTOFF_SHAPE):
        k = search_file(data[j + 4:], FILTER_MODE_SHAPE)
        j = j + 4 + k if k > -1 else -1
    return j if j > -1 else first


def _stores_to(data: bytes, addr: int, span: int = 3) -> list:
    """Offsets of every absolute or indexed store naming addr..addr+span-1."""
    out = []
    for j in range(len(data) - 2):
        if data[j] in (0x8D, 0x9D, 0x99, 0x8E, 0x8C):
            a = data[j + 1] | data[j + 2] << 8
            if addr <= a < addr + span:
                out.append(j)
    return out


@dataclass
class FilterInfo:
    addr: int      # C64 address of the parallel array (resonance byte of #0)
    offset: int    # the same, as an offset into sid.data
    passband: int  # $D418 & $70
    cutoff: int    # the value every note's sweep starts from
    status: int    # offset of the per-instrument status array (bit $20 = on)
    # The sweep stops once the accumulator reads >= $80 (FILTER_SHAPE_CLAMP).
    clamp: bool = False
    # Nothing but the sweep writes the accumulator: no note resets it, so
    # `cutoff` is only its power-on file byte and every note CONTINUES the
    # sweep from wherever the last one left it.
    free_running: bool = False
    # C64 address of a second per-voice term the player ADDS at the chip
    # (FILTER_SHAPE_ADDEND), 0 where there is none. It is not modelled -- it
    # steps on its own clock and wraps -- so `cutoff` already carries
    # FILTER_ADDEND_CENTRE in its place.
    addend: int = 0
    # Where `addend` is read (Delta): C64 addresses of the sawtooth array the
    # sweep adds into (`LDA cutoff,X / ADC step,Y / STA cutoff,X`) and of the
    # slow clock that steps `addend` -- (counter, reload,y, step,y), the bit-7
    # block `FILTER_SLOW_SHAPE` reads. () where it is not read, which is every
    # file but Delta; `goatwriter.filters.delta_filter_loop_plan` models it.
    saw: int = 0
    slow: tuple = ()


# 1c. **The slow clock that steps `base,X`** (Delta $C1EC, the bit-7 block of
#     the status byte):
#
#        C1EC  AC 2D C3  LDY $C32D
#        C1EF  DE 51 C3  DEC count,X
#        C1F2  10 10     BPL $C204
#        C1F4  B9 3E C4  LDA reload,Y     ; period - 1 frames
#        C1F7  9D 51 C3  STA count,X
#        C1FA  BD 4B C3  LDA base,X
#        C1FD  18        CLC
#        C1FE  79 3F C4  ADC slow,Y       ; the slow step
#        C201  9D 4B C3  STA base,X
#
#     Read only to MODEL the addend (`FilterInfo.slow`); the two `count,X` and
#     the two `base,X` operands must agree, and `base` must be the addend the
#     sweep's own shape names.
FILTER_SLOW_SHAPE = ("AC ?? ?? DE ?? ?? 10 10 B9 ?? ?? 9D ?? ?? BD ?? ?? 18 "
                     "79 ?? ?? 9D ?? ??")


# The interleaved dialect's filter, which `FILTER_SHAPE` cannot reach because
# that shape encodes the classic engine's per-instrument ACCUMULATOR --
# `LDA cutoff,X / CLC / ADC step,Y / STA cutoff,X / STA $D416`. This engine does
# no arithmetic at the chip: its per-frame block is a FLUSH of an array some
# other routine advances (`LDY sel / LDA cut_hi,Y / STA $D416`), and the sweep
# is a 16-bit bidirectional ping-pong between per-voice limits elsewhere.
#
# Anchored on the flush, because that is the instruction naming the cell we
# want. Anchoring on a store to the cell's own address would encode ONE BUILD's
# number: five of the six files keep it at $1A74 and Lakers_vs_Celtics at
# $1A9C, and a search for $1A74 finds nothing in that file.
ILV_FILTER_FLUSH = "AC ?? ?? B9 ?? ?? 8D 16 D4"
# `LDA record,Y / STA cut_hi,X` at note start -- names the record table.
ILV_FILTER_LOADER = "B9 ?? ?? 9D {lo:02X} {hi:02X}"
# `LDA instr+12,X / ASL A x3` -- the record byte holding the filter PROGRAM
# number, times the table's stride of 8. One indirection deeper than the
# classic engine, which indexes its filter array by the instrument itself.
ILV_FILTER_PROGRAM = "BD {lo:02X} {hi:02X} 0A 0A 0A"
# `LDA instr+7,X / AND #$20 / BEQ` -- the SAME enable bit the classic engine
# uses, at the same record offset. Only the record layout and the indirection
# differ between the two dialects.
ILV_FILTER_ENABLE = "BD {lo:02X} {hi:02X} 29 20 F0 ??"
ILV_FILTER_STRIDE = 8
ILV_FILTER_PROGRAM_OFF = 12
ILV_FILTER_ENABLE_OFF = 7


@dataclass(frozen=True)
class IlvFilterInfo:
    """One stride-8 filter record per PROGRAM, not per instrument.

    Field map, read out of the note-start loader (every entry confirmed by the
    per-voice cell it is stored into):

        +0 cutoff high start   +1 cutoff low start
        +2 step high           +3 step low          (one 16-bit per-frame step)
        +4 upper limit         +5 lower limit       (the ping-pong bounds)
        +6 bits 0-2 << 4 = the $D418 passband; bit 7 = initial direction,
           SET meaning up -- the player stores 0 for up and $FF for down and
           its sweep branches on `BNE`, so the sense is inverted twice
        +7 high nibble = resonance, ORed into $D417 with a routing mask

    `table` is a file offset; `program_off` and `enable_off` are offsets into
    the INSTRUMENT record.
    """
    table: int
    program_off: int = ILV_FILTER_PROGRAM_OFF
    enable_off: int = ILV_FILTER_ENABLE_OFF
    stride: int = ILV_FILTER_STRIDE


def find_ilv_filter(sid: SidFile, det: Detection) -> "IlvFilterInfo | None":
    """The interleaved dialect's filter table, or None.

    Under-reads by design, exactly as `find_filter` does: every gate can only
    refuse a file. Both the program index and the enable test are searched at
    the address they are EXPECTED to name -- computed from `instr_start` --
    so they confirm the layout rather than discover it, and a player whose
    twelfth record byte is something else does not match.
    """
    if det.instr_start < 0 or det.instr_stride <= ILV_FILTER_PROGRAM_OFF:
        return None
    data = sid.data
    f = search_file(data, ILV_FILTER_FLUSH)
    if f <= -1 or f + 6 >= len(data):
        return None
    cut_hi = data[f + 4] | data[f + 5] << 8
    ld = search_file(data, ILV_FILTER_LOADER.format(lo=cut_hi & 0xFF,
                                                    hi=cut_hi >> 8))
    if ld <= -1:
        return None
    table = sid.to_offset(data[ld + 1] | data[ld + 2] << 8)
    if not 0 <= table < len(data):
        return None

    instr_cpu = sid.to_address(det.instr_start)
    prog = instr_cpu + ILV_FILTER_PROGRAM_OFF
    enable = instr_cpu + ILV_FILTER_ENABLE_OFF
    if search_file(data, ILV_FILTER_PROGRAM.format(lo=prog & 0xFF,
                                                   hi=prog >> 8)) <= -1:
        return None
    if search_file(data, ILV_FILTER_ENABLE.format(lo=enable & 0xFF,
                                                  hi=enable >> 8)) <= -1:
        return None
    return IlvFilterInfo(table=table)


def find_master_volume(sid: SidFile) -> Optional[int]:
    """The $D418 volume nibble the play entry's immediate write holds, or None.

    The low nibble of `FILTER_MODE_ENTRY_SHAPE`'s `LDA #imm` (the high nibble
    is the passband `find_filter` reads). None where the shape is absent or the
    level is $F, which is what GoatTracker plays anyway (`gplay.c:44`).
    Primary-path read, no rescue, no trace.
    """
    e = search_file(sid.data, FILTER_MODE_ENTRY_SHAPE)
    if e <= -1:
        return None
    level = sid.data[e + 7] & 0x0F
    return None if level == 0x0F else level


# The position-driven volume write: `LDA #base; SEC; SBC pos; CMP #$0F; BCS +5;
# ORA #$10; STA $D418`. Sanxion's `$B0E6` (base $84, pos $B514). Corpus census
# (2026-11-04): this exact spelling occurs in Sanxion.sid and no other file.
MASTER_FADE_SHAPE = "A9 ?? 38 ED ?? ?? C9 0F B0 05 09 10 8D 18 D4"
# The second spelling: the clamp is `BCC +2 / LDA #$0F` and the write sits inside
# the row fetch (Confuzion `$0956`, base $A0, pos $0BC2), so it fires only on a
# row carrying an instrument byte (bit 7), not every frame.
MASTER_FADE_SHAPE_FETCH = "A9 ?? 38 ED ?? ?? C9 0F 90 02 A9 0F 8D 18 D4"
# The tune-end volume write: `LDA #$00 / STA flag / STA $D418 / CLI`. Dynamic
# census (siddump with a PC hook on every `$D418` store, all 95 files, every
# subtune, 600 s; 2026-11-06): a `$D418` low nibble of 0 written after the
# first frames by an explicit-zero routine occurs in Confuzion.sid (`$08BF`,
# once, call 15650) and Up_up_and_Away.sid (`$C79D`, a different spelling:
# it ends in RTS, and that file is refused as no Hubbard player). The fade
# files (Chain_Reaction, Master_of_Magic, Spellbound, Thing_on_a_Spring, Zoids,
# Zoolook, Sanxion) reach 0 through the position/level formula, not here.
TUNE_END_VOLUME_SHAPE = "A9 00 8D ?? ?? 8D 18 D4 58"
# The stop state's zeroing block: `LDA #$00 / LDX last / LDY base,X / STA
# $D404,Y / DEX / BPL`. Kings_of_the_Beach_ingame `$90AD` runs it on the play
# call after the `$FE` handler (`$9121`, `JSR $9070`) sets the stop flag, so
# every voice's `$D404` reads `$00` in one frame and the player then only
# runs its pulse/filter tail (`JMP $9336`). Static census over the 95 Hubbard
# files (2026-11-22, `A9 00 AE ?? ?? BC ?? ?? 99 04 D4 CA 10 F7`): 28 files.
STOP_ZEROES_CTRL_SHAPE = "A9 00 AE ?? ?? BC ?? ?? 99 04 D4 CA 10 F7"


def master_fade_is_fetch(sid: SidFile) -> bool:
    """True when `find_master_fade` matched the row-fetch spelling."""
    return (search_file(sid.data, MASTER_FADE_SHAPE) <= -1
            and search_file(sid.data, MASTER_FADE_SHAPE_FETCH) > -1)


def master_fade_every_fetch(sid: SidFile) -> bool:
    """True when the row-fetch write follows the STATUS byte, so every fetch
    writes `$D418` (Thing_on_a_Spring `$C0B8`: `STA status / AND #$1F / STA
    wait,X / LDA #base`). Confuzion's sits behind the status byte's bit 7,
    after the instrument byte's own `AND #$1F`, and fires only on a row that
    names an instrument.
    """
    return search_file(sid.data, "8D ?? ?? 29 1F 9D ?? ?? "
                       + MASTER_FADE_SHAPE_FETCH) > -1


def find_master_fade(sid: SidFile) -> Optional[Tuple[int, int]]:
    """`(base, voice)` of a volume derived from an orderlist position, or None.

    The shape's `SBC abs` names one element of the per-voice position array
    the orderlist reader steps (`INC array,X`); `voice` is the distance from
    that array's base. Refused (None) unless exactly one `INC abs,X` names an
    address within two below the operand, so a variable that is not a
    position array is not read as one.
    """
    data = sid.data
    e = search_file(data, MASTER_FADE_SHAPE)
    if e <= -1:
        e = search_file(data, MASTER_FADE_SHAPE_FETCH)
    if e <= -1:
        return None
    base = data[e + 1]
    pos = data[e + 4] | data[e + 5] << 8
    bases = set()
    for i in range(len(data) - 2):
        if data[i] == 0xFE:                       # INC abs,X
            a = data[i + 1] | data[i + 2] << 8
            if 0 <= pos - a <= 2:
                bases.add(a)
    if len(bases) != 1:
        return None
    return base, pos - bases.pop()


def find_filter(sid: SidFile, det: Detection) -> "FilterInfo | None":
    """The per-instrument filter array, or None when the player has no filter.

    Under-reads by design: every gate here can only refuse a file, so a player
    without the routine, without a readable start cutoff, or without a mode
    write keeps the empty filter table it has always had.
    """
    if det.instr_start < 0:
        return None
    data = sid.data
    i = search_file(data, FILTER_SHAPE)
    d = 0                                  # operand shift of the clamp spelling
    addend_shift = 0                       # extra shift of the resctl load
    if i <= -1:
        i = search_file(data, FILTER_SHAPE_CLAMP)
        d = 2
    if i <= -1:
        i = search_file(data, FILTER_SHAPE_ADDEND)
        d = 0                              # not the clamp's shift
        if i > -1:
            addend_shift = 3
    if i <= -1:
        return None
    clamp = d == 2

    status_var = data[i + 1] | data[i + 2] << 8
    step = data[i + 12 + d] | data[i + 13 + d] << 8
    cutoff_var = data[i + 15 + d] | data[i + 16 + d] << 8
    resctl = data[i + 21 + d + addend_shift] | data[i + 22 + d + addend_shift] << 8
    # The layout claim, tested rather than assumed: one array, resonance then
    # step. A file where the two operands are not adjacent is reading some
    # other pair of tables and is not ours to interpret.
    if resctl != step - 1:
        return None

    j = _filter_mode_write(data)
    if j <= -1:
        return None
    passband = data[j + 1] & 0x70
    if not passband:
        e = search_file(data, FILTER_MODE_ENTRY_SHAPE)
        if e > -1:
            passband = data[e + 7] & 0x70
    if not passband:
        return None  # filter switched off at the mode register: nothing to say

    cutoff = -1
    for shape in FILTER_CUTOFF_SHAPES:
        k = search_file(data, shape.format(lo=cutoff_var & 0xFF,
                                           hi=cutoff_var >> 8))
        if k > -1:
            cutoff = data[k + 1]
            break
    if cutoff < 0:
        cutoff = _burst_cutoff_start(data, cutoff_var)
    free_running = False
    if cutoff < 0 and _stores_to(data, cutoff_var) == [i + 14 + d]:
        # The sweep's own `STA cutoff,X` is the only writer: nothing resets
        # it, so there is no start value to read because there is none.
        at = sid.to_offset(cutoff_var)
        if 0 <= at < len(data):
            cutoff, free_running = data[at], True
    if cutoff < 0:
        return None

    m = search_file(data, FILTER_STATUS_SHAPE.format(lo=status_var & 0xFF,
                                                    hi=status_var >> 8))
    if m <= -1:
        return None
    status = sid.to_offset(data[m + 1] | data[m + 2] << 8)

    offset = sid.to_offset(resctl)
    if not 0 <= offset < len(data) or not 0 <= status < len(data):
        return None
    addend = 0
    saw = 0
    slow: tuple = ()
    if addend_shift:
        addend = data[i + 18] | data[i + 19] << 8
        cutoff = (cutoff + FILTER_ADDEND_CENTRE) & 0xFF
        saw = cutoff_var
        slow = _filter_slow_clock(data, addend)
    return FilterInfo(addr=resctl, offset=offset, passband=passband,
                      cutoff=cutoff, status=status, clamp=clamp,
                      free_running=free_running, addend=addend, saw=saw,
                      slow=slow)


def _filter_slow_clock(data: bytes, addend: int) -> tuple:
    """(count, reload, step) addresses of the clock stepping `addend`, or ().

    `FILTER_SLOW_SHAPE`, kept only where its two `count,X` operands agree and
    its two `base,X` operands both name `addend`."""
    k = search_file(data, FILTER_SLOW_SHAPE)
    if k <= -1:
        return ()

    def word(at: int) -> int:
        return data[k + at] | data[k + at + 1] << 8

    count, reload, count2 = word(4), word(9), word(12)
    base, step, base2 = word(15), word(19), word(22)
    if count != count2 or base != addend or base2 != addend:
        return ()
    return (count, reload, step)


# The pattern-fetch shape that consumes a second operand byte. Warhawk $10EC:
#
#     10EC  C8        INY
#     10ED  B1 FD     LDA (patt),Y      ; the command operand
#     10EF  10 0F     BPL instrument    ; < $80 -> an instrument number instead
#     10F1  9D B7 15  STA slidelo,X     ; >= $80 -> slide step LOW + direction
#     10F4  C8        INY
#     10F5  B1 FD     LDA (patt),Y      ; <- the byte H2G never consumed
#     10F7  9D BA 15  STA slidehi,X     ; slide step HIGH
#
# The two `STA abs,X` targets are the low and high halves of the 16-bit value
# the slide routine adds to the voice frequency each frame (Warhawk $1320:
# `LDA slidelo,X / AND #$7E` and `SBC/ADC slidehi,X`, written to $D400/$D401).
#
# Not every player has it. Of 95 corpus files 41 match this shape and **none**
# match a one-byte variant of it -- the rest have a differently shaped fetch
# routine altogether. Version 5 (Battle of Britain, Gremlins) and Commando are
# among those that do not, which is why the original VB6 tool -- written and
# verified against Commando -- never needed the second byte and why the
# byte-exact fixture does not move when this is honoured.
SLIDE_OPERAND_SHAPE = "C8 B1 ?? 10 ?? 9D ?? ?? C8 B1 ?? 9D ?? ??"


# Zero-page spelling of the same fetch, a FALLBACK consulted only where the
# `STA abs,X` one above matched nothing. Mega_Apocalypse $4B5E stores the
# first operand byte to zero page and the second to an absolute table:
#
#     4B5E  C8        INY
#     4B5F  B1 FA     LDA (patt),Y
#     4B61  10 0D     BPL $4B70         ; < $80 -> an instrument number
#     4B63  95 D3     STA $D3,X         ; >= $80 -> slide, first byte (zero page)
#     4B65  C8        INY
#     4B66  B1 FA     LDA (patt),Y
#     4B68  9D 62 4F  STA $4F62,X       ; second byte
#
# The abs,X-only shape never matched it, so the decoder read the second byte
# as the NOTE and the note as the next event's header: every pattern holding
# a slide went out of step from there (frames 7060-7106 of voice 0: the
# original's notes `01 21 03 21 ...` came out as one 22-row noise event).
# Only Mega_Apocalypse matches this among the 95 corpus files.
SLIDE_OPERAND_ZP_SHAPE = "C8 B1 ?? 10 ?? 95 ?? C8 B1 ?? 9D ?? ??"
# Its consumer, Mega_Apocalypse $4D3A: Flash Gordon's `CMP #$BF` /
# `AND #$3F` high-first dialect, with zero-page loads and the SEC after the
# self-modifying store:
#
#     4D3A  B5 D3     LDA $D3,X
#     4D3C  F0 2D     BEQ
#     4D3E  C9 BF     CMP #$BF
#     4D40  90 16     BCC
#     4D42  29 3F     AND #$3F
#     4D44  8D 52 4D  STA $4D52
#     4D47  38        SEC
#     4D48  B5 C3     LDA $C3,X
#     4D4A  FD 62 4F  SBC $4F62,X
SLIDE_HIGH_FIRST_ZP_SHAPE = "B5 ?? F0 ?? C9 BF 90 ?? 29 3F 8D ?? ?? 38 B5 ?? FD ?? ??"


def _find_slide_operand(data: bytes) -> bool:
    if search_file(data, SLIDE_OPERAND_SHAPE) >= 1:
        return True
    return search_file(data, SLIDE_OPERAND_ZP_SHAPE) >= 1


# The instrument-indexed note transpose. Food Feud $90F8, anchored on the
# instruction that names the table:
#
#     90F8  C8        INY
#     90F9  B1 FA     LDA ($FA),Y      ; the pattern's instrument operand
#     90FB  9D 26 95  STA $9526,X      ; the voice's instrument index
#     90FE  AA        TAX              ; X := instrument
#     90FF  BD 6D 95  LDA $956D,X      ; <-- the table this shape names
#     9102  AE 2E 95  LDX $952E        ; back to the voice index
#     9105  9D 44 95  STA $9544,X      ; the voice's standing transpose
#     ...
#     9111  29 7F     AND #$7F
#     9113  18        CLC
#     9114  7D 44 95  ADC $9544,X      ; note + transpose, EVERY note
#     9117  9D 23 95  STA $9523,X
#     911A  0A A8 B9 10 94             ; ASL / TAY / LDA freqtbl,Y
#
# The bare `TAX / LDA abs,X / LDX abs / STA abs,X` matches three corpus files
# (Chicken_Song $14BE and Hollywood_or_Bust $08A0 are a different shape that
# happens to spell the same four opcodes); the instrument fetch in front of
# it and the `ADC reg,X` on the same register within reach behind it are
# what make it this mechanism, and with both required Food_Feud is the only
# match in the corpus (C:/t/food-feud-needs-an-instrumen/shape_census.py at
# v0.5.486). The register the STA names is checked against the ADC's, so a
# match is a table whose value really reaches the note.
INSTR_TRANSPOSE_SHAPE = "B1 ?? 9D ?? ?? AA BD ?? ?? AE ?? ?? 9D ?? ??"
INSTR_TRANSPOSE_ADC_REACH = 50


def instr_transpose_table(data: bytes, det: Detection) -> bytes:
    """The per-instrument note-transpose table's bytes, one per record.

    Empty unless `det.instr_transpose` is set. One byte per instrument the
    player has, and never past the instrument records themselves: Food
    Feud's table sits immediately below them ($956D + 14 == $957B, the
    instrument start), and `instr_used` is over-counted until
    `_bound_instruments` has run, so the record start is the bound that
    holds at every point of detection.
    """
    off = det.instr_transpose
    if off < 0:
        return b""
    n = max(det.instr_used, 0)
    if 0 <= off < det.instr_start:
        n = min(n, det.instr_start - off)
    return bytes(data[off:off + n])


def _find_instr_transpose(sid: SidFile, det: Detection) -> int:
    """File offset of the per-instrument note-transpose table, or -1."""
    data = sid.data
    at = search_file(data, INSTR_TRANSPOSE_SHAPE)
    while at >= 1:
        table = data[at + 7] | data[at + 8] << 8
        reg = data[at + 13:at + 15]
        end = min(at + 15 + INSTR_TRANSPOSE_ADC_REACH, len(data) - 3)
        for j in range(at + 15, end):
            if data[j] == 0x7D and data[j + 1:j + 3] == reg:
                off = sid.to_offset(table)
                if 0 < off < len(data) - max(det.instr_used, 0):
                    return off
                break
        nxt = search_file(data[at + 1:], INSTR_TRANSPOSE_SHAPE)
        at = at + 1 + nxt if nxt >= 1 else -1
    return -1


# The fetch above says a second byte exists. It does not say which half of the
# step it is -- and two players disagree, with the *same* fetch shape.
#
# Warhawk $1320 is the reading this converter was built on:
#
#     1320  BD B7 15  LDA slidelo,X
#     1325  29 7E     AND #$7E          ; the operand IS the step's low half
#     132A  BD B7 15  LDA slidelo,X
#     132D  29 01     AND #$01          ; ...and its bit 0 is the direction
#     132F  F0 1C     BEQ add
#     1332  BD B4 15  LDA freqlo,X / SBC $1588 / STA $D400,Y
#     133E  BD B1 15  LDA freqhi,X
#     1341  FD BA 15  SBC slidehi,X     ; the second byte is the HIGH half
#
# Flash Gordon $12EB puts the halves the other way round, and takes the
# direction from a threshold rather than a bit:
#
#     12EB  BD 40 15  LDA slidelo,X
#     12F0  C9 BF     CMP #$BF
#     12F2  90 1A     BCC up            ; < $BF adds, >= $BF subtracts
#     12F4  29 3F     AND #$3F          ; the operand is the step's HIGH half,
#     12F6  8D 07 13  STA $1307         ; self-modified into the SBC below
#     12FA  BD 3A 15  LDA freqlo,X
#     12FD  FD 3D 15  SBC slidehi,X     ; the second byte is the LOW half
#     1303  BD 37 15  LDA freqhi,X
#     1306  E9 08     SBC #$08          ; <- operand written at $12F6
#
# Read Flash Gordon's bytes Warhawk's way round and the step comes out about
# 256 times too large, which then saturates the 8-bit pattern column: **all 15
# corpus files whose slide parameter sits on that clamp are in this dialect.**
#
# The census partitions cleanly, the same way the effect byte's two formats do:
# of 95 corpus files 25 have Warhawk's consumer and 22 have this one, and
# **none has both**. 22 of the 41 files with the two-byte fetch are in this
# dialect and were being decoded with the halves swapped. The `CMP` immediate
# is $BF in all 22 and the mask is $3F in all 22, so both are literals here
# rather than parameters.
SLIDE_HIGH_FIRST_SHAPE = \
    "BD ?? ?? F0 ?? C9 BF 90 ?? 29 3F 8D ?? ?? 38 BD ?? ?? FD ?? ??"

# The `CMP #$BF` above: an operand at or above this subtracts.
SLIDE_HIGH_FIRST_DOWN = 0xBF
# The `AND #$3F`: which bits of the operand are the step's high half.
SLIDE_HIGH_FIRST_MASK = 0x3F


def _find_slide_high_first(data: bytes) -> bool:
    if search_file(data, SLIDE_HIGH_FIRST_SHAPE) >= 1:
        return True
    return search_file(data, SLIDE_HIGH_FIRST_ZP_SHAPE) >= 1


# --- Vibrato ---------------------------------------------------------------
#
# The pitch movement that is in no byte the ripper reads. The player applies it
# *between* the frequency-table lookup and the SID write, so nothing in a
# pattern or an instrument record shows it happening -- only the one byte that
# parameterises it. 33 corpus files moved the pitch not at all where the
# original does, and 20 of those originals are vibrato-shaped (their movement
# returns rather than travels); see H2G-CONVERSION-METHOD.md section 7.dd.
#
# Warhawk $11EF, the parameter split -- one record byte carries both halves:
#
#     11E7  B9 3C 16  LDA record+5,Y
#     11EA  D0 03     BNE on            ; zero -> no vibrato at all
#     11EF  48        PHA
#     11F0  29 78     AND #$78          ; bits 3-6: the amplitude bound
#     11F2  4A 4A 4A  LSR A x3
#     11F5  9D C3 15  STA bound,X
#     11F8  68        PLA
#     11F9  29 07     AND #$07          ; bits 0-2: a right-shift
#     11FB  8D 8A 15  STA shift
#
# ... and $1221, the depth, which is the whole reason this maps onto
# Goattracker at all:
#
#     1221  BD 7F 15  LDA note,X
#     1224  0A A8     ASL A / TAY
#     1226  38        SEC
#     1227  B9 AC 14  LDA freqtbl+2,Y
#     122A  F9 AA 14  SBC freqtbl,Y     ; the semitone interval AT THIS NOTE
#     122D  8D 8C 15  STA depth         ; ...then >> shift
#
# That is `gplay.c:786-792` in 6502: a speed-table left side with bit $80 set
# makes Goattracker compute the speed as the semitone interval at the current
# note shifted right by the table's right byte. The player and the tracker
# express the depth the same way.
#
# The census is unusually clean -- **56 of 95 files match the split, all 56
# with the masks $78 and $07, and all 56 also have the note-relative depth.**
# Unlike the effect byte at +7, this one is a shared format.
VIBRATO_SHAPE = "48 29 78 4A 4A 4A 9D ?? ?? 68 29 07 8D ?? ??"

# The two stores are the only thing that varies across the family. 56 files
# keep the bound in `STA abs,X` and the shift in `STA abs`; five reach the same
# two cells in zero page, which is one byte shorter for the indexed store and
# so misses the shape above by a single addressing mode:
#
#     W_A_R $E642   48 29 78 4A 4A 4A 95 D3 68 29 07 8D FE E8
#     canonical     48 29 78 4A 4A 4A 9D ?? ?? 68 29 07 8D ?? ??
#                                      ^^ STA $D3,X, not STA abs,X
#
# Same PHA/mask/LSR/PLA/mask structure, same $78 and $07, same `LDA record+5,Y`
# feeding it -- so these are one routine in three addressing dialects, not
# three signatures. Ordered canonical-first, which keeps every file that
# already read correctly on exactly the byte pattern it always matched.
VIBRATO_SHAPE_ZP_BOUND = "48 29 78 4A 4A 4A 95 ?? 68 29 07 8D ?? ??"
VIBRATO_SHAPE_ZP_BOTH = "48 29 78 4A 4A 4A 95 ?? 68 29 07 85 ??"
VIBRATO_SHAPES = (VIBRATO_SHAPE, VIBRATO_SHAPE_ZP_BOUND, VIBRATO_SHAPE_ZP_BOTH)

# The depth, in the two forms the corpus uses: the interval stored to an
# absolute cell or to zero page. Nothing else differs, and 56 of 56 match one.
VIBRATO_DEPTH_SHAPES = (
    "0A A8 38 B9 ?? ?? F9 ?? ?? 8D ?? ??",
    "0A A8 38 B9 ?? ?? F9 ?? ?? 85 ??",
)

VIBRATO_BOUND_MASK = 0x78       # AND #$78 -- the amplitude bound...
VIBRATO_BOUND_SHIFT = 3         # ...>> 3, so 0..15
VIBRATO_SHIFT_MASK = 0x07       # AND #$07 -- the depth's right-shift


def _shape_matches(data: bytes, pattern: str) -> List[int]:
    """Every offset `pattern` matches at, ascending -- `search_file`'s plural.

    Kept local to detect.py rather than added to search.py, which is a
    line-for-line port of VB's `SSearchfile` and returns the first match by
    construction. Offsets start at 1 for the same reason `search_file` does.
    """
    values = [None if t == "??" else int(t, 16) for t in pattern.split()]
    limit = len(data) - len(values)
    head = values[0]
    out: List[int] = []
    i = 1
    while i <= limit:
        if head is not None:
            i = data.find(head, i, limit + 1)
            if i < 0:
                break
        if all(v is None or data[i + j] == v for j, v in enumerate(values)):
            out.append(i)
        i += 1
    return out


def _find_vibrato(sid: SidFile, det: Detection) -> Optional[int]:
    """Instrument-record offset of the vibrato byte, or None.

    The offset is read out of the `LDA record+n,Y` that feeds the split rather
    than assumed: it is +5 in every file that has the routine and resolves, and
    a file whose addressing this does not recognise returns None and gets no
    vibrato -- an under-read, never a wrong one, the same rule find_relocation
    and the instrument-index shape follow.

    The operand is resolved through `sid.to_offset` rather than against the
    table's load-space address, because a file that relocates part of itself at
    init names its instrument table in the *relocated* space. I, Ball copies
    $9000-$9FFF to $E000 and its vibrato reads `$E710`, which against the
    load-space table at `$970B` is an offset of 20485 and gets rejected;
    resolved through the relocation it is the same +5 as everywhere else. For a
    file with no relocation -- or any address that already resolves -- this is
    algebraically what it always was, so no other file can move.

    **Every match is tried, not just the first.** `search_file` returns the
    lowest offset the shape occurs at, and a file carrying two copies of the
    player has the shape twice -- once in each. Powerplay Hockey's copies sit
    at `$37FE` and `$45E5`; the instrument table the chains settle on is
    `$4A00` (§ 7.iiiii picked it as the one nearest the pattern pointers), and
    only the second copy reads it: `$45DD LDA $4A05,Y` is the familiar +5,
    where `$37F6 LDA $3BA5,Y` belongs to the *other* copy's table and lands
    3675 bytes below this one. Taking the first match and stopping made that a
    rejection, so the file got no vibrato at all -- three instruments
    (`$0AC9`, `$0AA9`, `$0A9B`) with 486 + 393 + 330 = 1209 reversals in the
    original and 0 in ours, the whole of its VIBRATO.md contribution. The
    backward-LDA test is already the discriminator; it just had one candidate
    to apply to. Corpus census, old rule against new: **Powerplay is the only
    file whose offset moves** (None -> 5), 95 of 95 detected without error.
    Same rule as everywhere else here -- widening a search can rescue a file
    that read nothing and cannot disturb one whose first match already
    resolved.
    """
    site = _find_vibrato_site(sid, det)
    return None if site is None else site[0]


def _find_vibrato_site(sid: SidFile,
                       det: Detection) -> Optional[Tuple[int, int]]:
    """`(record offset, file offset of the split)` for `_find_vibrato`.

    The second half is the VIBRATO_SHAPES match whose `LDA record+n,Y`
    resolved -- the copy of the player the chains settled on, which is the
    one `_find_vibrato_gate` must read (Powerplay Hockey's two copies).
    """
    data = sid.data
    matches = [at for shape in VIBRATO_SHAPES
               for at in _shape_matches(data, shape)]
    if not matches:
        return None
    if not any(search_file(data, s) >= 1 for s in VIBRATO_DEPTH_SHAPES):
        return None
    for at in matches:
        for k in range(at - 3, max(0, at - 26), -1):
            if data[k] in (0xB9, 0xBD):     # LDA abs,Y / LDA abs,X
                off = sid.to_offset(
                    data[k + 1] | data[k + 2] << 8) - det.instr_start
                if 0 <= off < det.instr_stride:
                    return off, at
    # Consulted only where the record read above found nothing (the rescue
    # rule): the patched-immediate spelling of the interleaved-classic files.
    for at in matches:
        off = _patched_split_record_offset(sid, det, at)
        if off is not None:
            return off, at
    return None


# --- ...and the spelling where the split reads a patched immediate -----------
#
# The six interleaved-classic files (Go_Go_Dash, Lakers_vs_Celtics, Lion_Heart,
# Pacific_Coast, Radio_ACE, Sun_Never_Shines) split a vibrato byte that is not
# loaded from the record at the split. Go_Go_Dash, with the instrument table
# at $1B4E (a 16-byte stride, X the byte offset into it):
#
#     147B  BD 5B 1A  LDA $1A5B,X      ; the voice's current vibrato byte
#     147E  D0 03     BNE on
#     1480  4C 4A 15  JMP past         ; zero -> none
#     1483  8D 92 14  STA $1492        ; patch the LDA #imm below
#     1491  A9 00     LDA #imm         ; <- the byte
#     1493  48        PHA              ; the split, as everywhere else
#
# and that cell has two writers, one per origin of the byte:
#
#     11C6  B1 FA     LDA ($FA),Y      ; the pattern command `$86 nn`
#     11C8  9D 5B 1A  STA $1A5B,X
#
#     12ED  BD 50 1B  LDA $1B50,X      ; the INSTRUMENT RECORD, +2 here
#     12F0  8D FF 12  STA $12FF        ; patch the LDA #imm below
#     12FE  A9 00     LDA #imm
#     1300  9D 5B 1A  STA $1A5B,X
#
# guarded by `LDA $1A62 / BNE skip` at $12E8, where $1A62 is zeroed at the top
# of every pattern event and set by `$86`. So the record's byte is the default
# and the pattern command overrides it for that event; the override is not
# read here (the census of `$86` operands is in the task that opened this).
# The offset is the record read two patches back.
PATCHED_SPLIT_REACH = 24        # bytes before the split the cell's load sits


def _patched_split_record_offset(sid: SidFile, det: Detection,
                                 at: int) -> Optional[int]:
    """Record offset of the vibrato byte for a split at data index `at` whose
    `LDA #imm` is patched from a per-voice cell, or None.

    `LDA cell,X / BNE / JMP / STA imm_operand` before the split names the
    cell; its writer `LDA #imm / STA cell,X` is itself patched by
    `LDA record+n,X / STA imm_operand`, which is the read wanted. Every link is
    an exact byte shape and every address must resolve into the file, so an
    unfamiliar spelling returns None -- an under-read, never a wrong one.
    """
    data = sid.data
    if at < 3 or data[at - 2] != 0xA9:                      # LDA #imm / PHA
        return None
    operand_addr = sid.to_address(at - 1)
    cell = None
    for k in range(at - 3, max(0, at - PATCHED_SPLIT_REACH), -1):
        if (data[k] == 0x8D and data[k + 1] | data[k + 2] << 8
                == operand_addr and k >= 8
                and data[k - 8] == 0xBD and data[k - 5] == 0xD0
                and data[k - 3] == 0x4C):
            cell = data[k - 7], data[k - 6]
            break
    if cell is None:
        return None
    return _patched_cell_record_offset(sid, det, cell)


def _patched_cell_record_offset(sid: SidFile, det: Detection,
                                cell: Tuple[int, int]) -> Optional[int]:
    """Record offset the per-voice cell `cell` (low, high operand bytes) is
    loaded from: its writer `LDA #imm / STA cell,X` is itself patched by
    `LDA record+n,X / STA imm_operand`, which is the read wanted."""
    data = sid.data
    for w in range(2, len(data) - 2):
        if (data[w] != 0x9D or (data[w + 1], data[w + 2]) != cell
                or data[w - 2] != 0xA9):
            continue
        patch = sid.to_address(w - 1)
        for k in range(3, len(data) - 2):
            if (data[k] == 0x8D and data[k + 1] | data[k + 2] << 8 == patch
                    and data[k - 3] == 0xBD):
                off = sid.to_offset(
                    data[k - 2] | data[k - 1] << 8) - det.instr_start
                if 0 <= off < det.instr_stride:
                    return off
    return None


# --- ...and the per-record vibrato DELAY the same six files carry -----------
#
# Ahead of the split's `LDA cell,X / BNE / JMP / STA imm` the `$1003` family
# has a second per-voice countdown. Lion_Heart, with the table at $1B4B and
# its 16-byte stride:
#
#     1486  BD 5E 1A  LDA $1A5E,X      ; the voice's vibrato delay
#     1489  F0 06     BEQ $1491        ; 0 -> run the update
#     148B  DE 5E 1A  DEC $1A5E,X      ; else count it down
#     148E  4C 4A 15  JMP $154A        ; ...and skip the update AND the store
#     1491  A9 00     LDA #imm         ; <- the vibrato byte (patched)
#     1493  48        PHA              ; the split
#
# and the cell is written at every note fetch from a patched immediate
# (`LDA #imm / STA $1A5E,X` at $1303, `LDA $1B59,X / STA $1304` at $12F3):
# record +14. So the oscillator is silent for `delay + 1` frames from the
# note, longer than the `$1ACE,X < 4` gate wherever the record says so
# (Lion_Heart's records: 0, 5 and 13 frames; measured at v0.5.670, voice 1's
# `$0FB9` first moves at frame 14, ours at 4). The update itself waits too, so
# the oscillator's counter does not run during the delay.
VIBRATO_DELAY_SHAPE = "BD ?? ?? F0 06 DE ?? ?? 4C ?? ?? A9 ?? 48"
VIBRATO_DELAY_AT = 13           # the split's PHA is this far from the BD


def _find_vibrato_delay_offset(sid: SidFile, det: Detection,
                               at: int) -> Optional[int]:
    """Record offset of the per-record vibrato delay for the split at data
    index `at`, or None. Every link is an exact byte shape and must resolve
    into the file (the rescue rule: an unfamiliar spelling is an under-read).
    """
    data = sid.data
    k = at - VIBRATO_DELAY_AT
    if k < 0 or not match_at(data, k, VIBRATO_DELAY_SHAPE):
        return None
    cell = (data[k + 1], data[k + 2])
    if (data[k + 6], data[k + 7]) != cell:      # DEC must name the same cell
        return None
    return _patched_cell_record_offset(sid, det, cell)


# --- The classic vibrato's gate --------------------------------------------
#
# The classic apply loop does not vibrate every frame of every note. Between
# the centring subtraction (`- (bound >> 1) * step`) and the walk that adds
# `ctr * step` back, every classic player carrying the split above tests one
# per-voice cell and skips the store when it is below an immediate. Two
# spellings, and they are two different mechanisms:
#
#   A, the COUNTER: Food_Feud $9247
#       9244  4C 34 92  JMP $9234         ; the subtraction loop's back edge
#       9247  BD 57 95  LDA $9557,X       ; note age in frames
#       924A  C9 09     CMP #$09
#       924C  90 20     BCC $926E         ; age < 9 -> no store this frame
#   `$9557,X` is zeroed by the note fetch (`$90CD STA $9557,X`, beside the
#   pattern-pointer reload every note goes through) and INC'd once per frame
#   after the register write (`$93F2 INC $9557,X`). So the gate is a DELAY:
#   the oscillator is silent for the note's first n frames and runs from
#   frame n on -- which is exactly what Goattracker's `vibdelay` is. It is the
#   SAME cell the expanding family adds to its step (goatwriter's
#   EXPANDING_VIBRATO_SHAPES; BMX_Kidz `$B388` both times), so one reading
#   covers the gate on the static files and the age on the expanding ones.
#
#   B, the DURATION: Sanxion $B257
#       B254  4C 44 B2  JMP $B244
#       B257  BD 1C B5  LDA $B51C,X       ; the note's raw pattern status byte
#       B25A  29 1F     AND #$1F          ; ...its duration field
#       B25C  C9 03     CMP #$03
#       B25E  90 20     BCC $B280         ; duration < 3 -> never vibrates
#   the triangle engine's gate (TRIANGLE_GATE_SHAPE) in the classic loop: a
#   per-note length threshold fixed before the note sounds, not a counter.
#
# Census, 2026-09-30, over the 55 corpus files `_find_vibrato` resolves
# (C:/t/classic-vibrato-gate/census.txt): every one but Sigma_Seven carries
# one of the four spellings below (absolute or zero-page cell), immediately
# after the subtraction loop's `JMP` -- 26 counter, 25 duration, 3 unread.
# On all five expanding files the counter-form cell IS the counter
# goatwriter._expanding_vibrato_counter reads (tests/test_vibrato.py).
#
# **UNREAD, not defaulted**: three operands are compares whose meaning has not
# been disassembled past the compare itself, and they read as no gate at all
# (`vibrato_gate` None, form "unread") rather than being folded into a number:
#   0   Ricochet            `CMP #$00 / BCC` can never branch -- a no-op
#                           gate, or a cell some other code rewrites.
#   240 Skate_or_Die_intro  the counter would have to reach 240 frames.
#   254 Thundercats         likewise 254.
# All three turned out to be operands the player rewrites per instrument
# (VIBRATO_GATE_STORE_SHAPE below), and are read from that table now; the
# UNREAD reading remains for a static operand with no such store.
# Sigma_Seven is the fourth: `$8254 LDA $849B,X` (its counter, INC'd at
# $835F) is followed by `LDY $8004,X` with no compare in between, so the load
# is dead and nothing gates -- read as no match, the old behaviour, until the
# player is traced to confirm the oscillator really runs from frame 0.
#
# Each shape is (form, pattern, cell operand at, cell is zero page, CMP
# operand at).
VIBRATO_GATE_SHAPES = (
    ("counter", "4C ?? ?? BD ?? ?? C9 ?? 90", 4, False, 7),
    ("counter", "4C ?? ?? B5 ?? C9 ?? 90", 4, True, 6),
    ("duration", "4C ?? ?? BD ?? ?? 29 1F C9 ?? 90", 4, False, 9),
    ("duration", "4C ?? ?? B5 ?? 29 1F C9 ?? 90", 4, True, 8),
    # Lakers_vs_Celtics $152B: the same counter compare behind a leftover
    # debug store to a VIC register (`LDA #$02 / STA $D02C`) that the other
    # five `$1003` files do not carry.
    ("counter", "4C ?? ?? A9 ?? 8D ?? D0 BD ?? ?? C9 ?? 90", 9, False, 12),
)
# How far past the split the gate may sit. The census spans +115..+137 bytes
# (the subtraction loop in between is the same routine in every copy); the
# bound keeps the scan off the player's unrelated compares further on.
VIBRATO_GATE_WINDOW = 160
# Operands read as UNREAD (see above) -- never a gate of their own value.
VIBRATO_GATE_UNREAD = frozenset({0x00, 0xF0, 0xFE})

# --- ...and where the compare's operand is rewritten per instrument --------
#
# Three of the four UNREAD operands above, and two operands that read as a
# number, are not constants at all: the player STOREs into the CMP's operand
# byte from a per-instrument table, every frame, before the compare runs.
# Thundercats, in the per-voice effect path:
#
#     EED2  BD B4 F2  LDA $F2B4,X       ; this voice's instrument
#     EED5  0A 0A 0A  ASL A x3          ; x 8, the record stride
#     EED8  A8        TAY
#     EEDC  B9 A1 F6  LDA $F6A1,Y       ; a field of the instrument record
#     EEE8  B9 87 F7  LDA $F787,Y       ; the gate, per instrument...
#     EEEB  8D 77 EF  STA $EF77         ; ...into the operand of
#     EF76  C9 FE     CMP #$FE          ; this compare (`$FE` is a leftover)
#
# so the gate of record `i` is the byte at `table + i * stride`, and the
# static operand says nothing. Mega_Apocalypse ($4C2F/$4C32 into $4CB1, its
# static `#$13`) and Star_Paws ($B1E2/$B1E5 into $B25A, `#$0F`) are the same
# code. Measured at runtime (py65, C:/t/selfmod-vibrato-gate/runtime_trace.txt):
# the operand each compare actually ran with equals `table[instrument * 8]`
# on every compare traced in all three.
#
# Recognised as `LDA table,Y / STA operand` where Y is the record offset:
# an `LDA record+n,Y` resolving inside the instrument record sits within
# VIBRATO_GATE_STORE_REACH bytes in front of the pair (12, 11 and 23 bytes
# in the three files). Without that, the Y is not known to be the record and
# the static reading stands.
VIBRATO_GATE_STORE_SHAPE = "B9 ?? ?? 8D %02X %02X"
VIBRATO_GATE_STORE_REACH = 32


@dataclass
class VibratoGate:
    """The classic vibrato's gate, once located -- `_find_vibrato_gate`.

    `form` is "counter" (dialect A: frames since the note fetch, a delay) or
    "duration" (dialect B: the note's stored length, a threshold); "unread"
    where the compare was found but its operand is one of
    VIBRATO_GATE_UNREAD, and then `gate` is None. `operand` is the raw CMP
    immediate in every case, `cell` the C64 address compared.

    Where the player rewrites the operand per instrument (see
    VIBRATO_GATE_STORE_SHAPE), `table` is the C64 address it is loaded from,
    `per_record[i]` the gate of record `i` (instr_start + i * stride), and
    `gate` is None: there is no one gate, and the static operand is a
    leftover. Read it through `gate_for`.
    """
    form: str
    gate: Optional[int]
    operand: int
    cell: int
    table: Optional[int] = None
    per_record: Tuple[int, ...] = ()

    def gate_for(self, record: Optional[int]) -> Optional[int]:
        """The gate record `record` runs under, or None if not known."""
        if self.table is None:
            return self.gate
        if record is None or not 0 <= record < len(self.per_record):
            return None
        return self.per_record[record]


def _gate_store_table(sid: SidFile, det: Detection,
                      operand_at: int) -> Optional[Tuple[int, Tuple[int, ...]]]:
    """(table address, gate per record) where the player stores the CMP
    operand at file offset `operand_at` out of `LDA table,Y` with Y the
    instrument record offset, else None. More than one such table: None.

    Y is a byte, so the player can index at most 256 // stride records; that
    many are read (bounded by the file), and the caller asks by record.
    """
    data = sid.data
    if det is None or det.instr_start < 0 or det.instr_stride <= 0:
        return None
    op = sid.to_address(operand_at)
    found = set()
    for at in _shape_matches(data, VIBRATO_GATE_STORE_SHAPE
                             % (op & 0xFF, op >> 8)):
        fed = False
        for k in range(at - 3, max(0, at - VIBRATO_GATE_STORE_REACH) - 1, -1):
            if data[k] != 0xB9:     # LDA abs,Y
                continue
            rec = sid.to_offset(data[k + 1] | data[k + 2] << 8)
            if 0 <= rec - det.instr_start < det.instr_stride:
                fed = True
                break
        if fed:
            found.add(data[at + 1] | data[at + 2] << 8)
    if len(found) != 1:
        return None
    table = found.pop()
    base = sid.to_offset(table)
    if base < 0:
        return None
    gates = []
    for i in range(256 // det.instr_stride):
        off = base + i * det.instr_stride
        if not 0 <= off < len(data):
            break
        gates.append(data[off])
    return (table, tuple(gates)) if gates else None


def _find_vibrato_gate(sid: SidFile, at: int,
                       det: Optional[Detection] = None
                       ) -> Optional[VibratoGate]:
    """The classic vibrato's gate after the split at file offset `at`.

    None where no spelling sits inside VIBRATO_GATE_WINDOW (Sigma_Seven), and
    None for a counter-form compare on a cell the player never increments --
    a counter that does not count is not this mechanism. The earliest
    position wins, as the first compare after the subtraction loop.

    With `det` (the instrument table located), a compare whose operand the
    player rewrites per instrument is read from that table instead
    (`_gate_store_table`), whatever its static byte says.
    """
    data = sid.data
    for k in range(at, min(len(data), at + VIBRATO_GATE_WINDOW)):
        for form, shape, cell_at, zp, imm_at in VIBRATO_GATE_SHAPES:
            if not match_at(data, k, shape):
                continue
            if zp:
                cell = data[k + cell_at]
                inc = "F6 %02X" % cell
            else:
                cell = data[k + cell_at] | (data[k + cell_at + 1] << 8)
                inc = "FE %02X %02X" % (cell & 0xFF, cell >> 8)
            if form == "counter" and search_file(data, inc) < 1:
                return None
            operand = data[k + imm_at]
            stored = (_gate_store_table(sid, det, k + imm_at)
                      if det is not None else None)
            if stored is not None:
                return VibratoGate(form, None, operand, cell,
                                   table=stored[0], per_record=stored[1])
            if operand in VIBRATO_GATE_UNREAD:
                return VibratoGate("unread", None, operand, cell)
            return VibratoGate(form, operand, operand, cell)
    return None


# --- ...and whether the counter holds the bound ----------------------------
#
# The classic update walks `ctr` between 0 and the bound, one step a frame the
# player runs. Its top turnaround comes in two families
# (tests/test_classic_vibrato_census.py): `clamp, step back` (`STA ctr / DEC
# dir / DEC ctr`) turns AT the bound, period `2 * bound`; `clamp-to-bound` --
# Mozart's `STA ctr / LDA #$FF / STA dir`, or the six `$1003` files' bare
# `STA ctr / DEC dir` -- writes the bound back over an increment that went one
# past it, so the counter sits on the bound for two updates, period
# `2 * bound + 1`:
#
#     Mozart   09C3  INC $0C24,X
#              09C6  LDA $0C30,X ; CMP $0C24,X
#              09CC  BCS $09D6          ; ctr <= bound -> done
#              09CE  STA $0C24,X        ; ctr = bound again
#              09D1  LDA #$FF ; STA $0C2D,X   ; and turn
#
# Read as the clamp itself: the `BCS` over a `STA ctr`, then either
# `LDA #$FF / STA dir` or a lone `DEC dir`. Mozart is the one family-A file;
# the others are Go_Go_Dash, Lakers_vs_Celtics, Lion_Heart, Pacific_Coast,
# Radio_ACE and Sun_Never_Shines (family C, whose bare `DEC dir` is not
# followed by a `DEC ctr` the way the stepping-back family's is).
VIBRATO_DWELL_SHAPES = (
    "B0 ?? 9D ?? ?? A9 FF 9D ?? ??",        # STA ctr,X / LDA #$FF / STA dir,X
    "B0 ?? 9D ?? ?? A9 FF 95 ??",
    "B0 ?? 95 ?? A9 FF 9D ?? ??",
    "B0 ?? 95 ?? A9 FF 95 ??",
)
# `STA ctr,X / DEC dir,X` -- a dwell only where no `DEC ctr,X` follows it.
VIBRATO_DWELL_BARE_SHAPE = "B0 ?? 9D ?? ?? DE ?? ??"
VIBRATO_DWELL_BARE_LEN = 8
VIBRATO_DWELL_STEP_BACK = (0xDE, 0xD6)       # DEC abs,X / DEC zp,X


# --- ...and how many times the depth is shifted ----------------------------
#
# The depth is the interval above the note, shifted right by the record's
# shift field. Two spellings of that loop exist. Las_Vegas_Video_Poker's tests
# the count FIRST, so a shift of `n` shifts `n` times:
#
#     520F  DEC $54D7 / BMI out        ; count first
#     5214  LSR A / ROR $54D9 / JMP $520F
#
# Mozart's tests it LAST, so a shift of `n` shifts `n + 1` times -- a shift of
# zero still halves the interval:
#
#     09EB  LSR A / ROR $0C20          ; shift, then count
#     09EF  DEC $0C1E / BPL $09EB
VIBRATO_SHIFT_LOOP_LAST = "4A 6E ?? ?? CE ?? ?? 10 F7"


def _find_vibrato_shift_extra(sid: SidFile, at: int) -> int:
    """1 where the depth loop after the split at file offset `at` shifts
    `shift + 1` times (count tested last), else 0."""
    data = sid.data
    for k in range(at, min(len(data), at + VIBRATO_GATE_WINDOW)):
        if match_at(data, k, VIBRATO_SHIFT_LOOP_LAST):
            return 1
    return 0


def _find_vibrato_dwell(sid: SidFile, at: int) -> bool:
    """Whether the classic update after the split at file offset `at` holds
    the counter on the bound for two updates (period `2 * bound + 1`)."""
    data = sid.data
    for k in range(at, min(len(data), at + VIBRATO_GATE_WINDOW)):
        if any(match_at(data, k, shape) for shape in VIBRATO_DWELL_SHAPES):
            return True
        if (match_at(data, k, VIBRATO_DWELL_BARE_SHAPE)
                and k + VIBRATO_DWELL_BARE_LEN < len(data)
                and data[k + VIBRATO_DWELL_BARE_LEN]
                not in VIBRATO_DWELL_STEP_BACK):
            return True
    return False


# --- The table-driven vibrato ----------------------------------------------
#
# The command-table engine (Hollywood or Bust, Chicken Song) has no vibrato
# byte in the shared $78/$07 format, and _find_vibrato returns None for both.
# Its movement is a *table*: an arbitrary LFO shape walked one entry per frame,
# which is a third form again -- neither the classic pair nor anything
# Goattracker has. Hollywood or Bust $05CE, the parameter split:
#
#     05CE  B9 00 0A  LDA record+5,Y    ; ...the same +5 the classic form uses
#     05D1  D0 03     BNE on
#     05D3  4C 91 06  JMP past          ; zero -> no vibrato at all
#     05D6  48        PHA
#     05D7  29 0F     AND #$0F          ; low nibble: how many units per step
#     05D9  8D 86 09  STA count
#     05DC  68        PLA
#     05DD  29 F0     AND #$F0          ; high nibble: WHICH LFO table
#     05DF  4A 4A 4A 4A  LSR A x4
#     05E3  AA        TAX
#     05E4  BD F3 09  LDA lfo_lo,X      ; the two pointer tables...
#     05E7  8D FA 05  STA $05FA         ; ...patched into the fetch below
#     05EA  BD F7 09  LDA lfo_hi,X
#     05ED  8D FB 05  STA $05FB
#
# then $05F3, the walk, and $060E, the unit:
#
#     05F3  BC B1 09  LDY lfo_index,X / INC lfo_index,X   ; one entry per frame
#     05F9  B9 DF 09  LDA table,Y / CMP #$FF              ; $FF wraps to 0
#     060E  BD 7A 09  LDA note,X / ASL / TAY
#     0613  38 B9 A7 08 F9 A5 08  SEC / LDA freq+2,Y / SBC freq,Y   ; interval
#     0622  4A 66 4D  LSR / ROR x4                        ; >> 4 -> the unit
#     0630  AC 86 09  LDY count / ... ADC ... DEY / BNE   ; unit x count
#     0652  68 F0 2F 30 17  PLA / BEQ / BMI               ; the entry sign
#     0657  A8 ... 18 65 ...  add (or, at $066E, AND #$7F and subtract) that
#                             many times, to the note frequency itself
#
# So the offset in frame `i` is `table[i] * count * (interval >> 4)`, applied
# as an absolute *position* relative to the note rather than integrated. Both
# corpus files carry the same four tables, and all four are triangles:
#
#     0: 0 1 0 -1                    len  4, peak 1
#     1: 0 1 2 1 0 -1                len  6, peak 2
#     2: 0 1 2 1 0 -1 -2 -1          len  8, peak 2
#     3: 0 1 2 3 2 1 0 -1 -2 -1      len 10, peak 3
#
# which is why this maps onto Goattracker at all: an arbitrary shape could not
# be approximated by a fixed triangle, and these are already triangles. The
# table PEAK gives the excursion and its LENGTH the period; the arithmetic is
# in goatwriter._table_vibrato_entry.
#
# **The interval is the semitone BELOW the note**, `freq(note) -
# freq(note-1)`: the note table starts at $08A7 in Hollywood or Bust (the
# arpeggio's `LDA $08A7,Y` with Y = note * 2), so the walk's `LDA $08A7,Y /
# SBC $08A5,Y` subtracts the entry before it. Measured on the original, sub 2
# voice 0 note 79 ($684C): the unit at count 4 is $174 = ($684C - $6270) >> 4
# * 4, not ($6E84 - $684C) >> 4 * 4 = $18C. Goattracker's note-relative speed
# takes the one ABOVE (gplay.c:631), so every mapping of this vibrato is
# about 6% (a semitone's ratio) deep. Until v0.5.589 this comment said the
# reverse ("the semitone ABOVE ... This mapping has no such error"),
# reading the table base as $08A5.
TABLE_VIBRATO_SHAPE = ("B9 ?? ?? D0 03 4C ?? ?? 48 29 0F 8D ?? ?? 68 29 F0 "
                       "4A 4A 4A 4A AA BD ?? ?? 8D ?? ?? BD ?? ?? 8D ?? ??")

# The walk: index per voice, one entry per frame, $FF wraps to 0.
TABLE_VIBRATO_LFO_SHAPE = ("BC ?? ?? FE ?? ?? B9 ?? ?? C9 FF D0 07 "
                           "A9 00 9D ?? ?? F0")

# The unit: the 16-bit semitone interval at the current note, then one
# `LSR A / ROR zp` per bit of right shift. The shift is COUNTED rather than
# assumed -- it is the 16 in the excursion arithmetic, and a player that
# shifted by 3 would bend twice as far for the same parameter byte.
TABLE_VIBRATO_UNIT_SHAPE = ("0A A8 38 B9 ?? ?? F9 ?? ?? 85 ?? "
                            "B9 ?? ?? F9 ?? ?? 4A 66 ??")

# The high nibble indexes the pointer tables, so no more than 16 of them; and
# the LO table is immediately followed by the HI one, which is what gives the
# count. Anything outside this is not the layout and the file gets no vibrato.
TABLE_VIBRATO_MAX_SHAPES = 16
# The end marker of an LFO table, and the bit that makes an entry negative.
TABLE_VIBRATO_END = 0xFF
TABLE_VIBRATO_SIGN = 0x80
# A table shorter than this is not an oscillation.
TABLE_VIBRATO_MIN_LEN = 2


@dataclass
class TableVibrato:
    """The command-table engine LFO vibrato, once located.

    `offset` is the instrument-record offset of the parameter byte (+5 in both
    corpus files, read out of the `LDA record,Y` rather than assumed).
    `unit_shift` is the player's own right shift on the semitone interval.
    `shapes` is (length, peak) per LFO table, indexed by the parameter byte's
    high nibble; an unreadable table is (0, 0) and yields no vibrato.
    `spans` is each table's peak-to-peak, `max - min` over its signed
    entries (0 where unreadable): `2 * peak` for a symmetric table, less
    for a lopsided one -- Hollywood_or_Bust's `00 01 02 01 00 81` spans 3
    units (-1..+2), not 4.
    """
    offset: int
    unit_shift: int
    shapes: Tuple[Tuple[int, int], ...]
    spans: Tuple[int, ...] = ()
    # The walk's per-voice index cell (`LDY cell,X / INC cell,X`, a C64
    # address; -1 unread) and each table's C64 address, by high nibble (0
    # where unreadable) -- what `goatwriter.lfo_wave` replays the walk with.
    index_cell: int = -1
    bases: Tuple[int, ...] = ()


def _table_vibrato_unit_shift(data: bytes) -> Optional[int]:
    """How far the player shifts the semitone interval right, or None."""
    at = search_file(data, TABLE_VIBRATO_UNIT_SHAPE)
    if at < 1:
        return None
    zp = data[at + 19]          # the `ROR zp` operand of the first pair
    shift, k = 1, at + 20
    while k + 2 < len(data) and data[k] == 0x4A and data[k + 1] == 0x66 \
            and data[k + 2] == zp:
        shift += 1
        k += 3
    return shift


def _read_lfo_table(sid: SidFile, addr: int) -> Tuple[int, int]:
    """(length, peak magnitude) of the LFO table at `addr`, or (0, 0)."""
    data = sid.data
    off = sid.to_offset(addr)
    if not 0 <= off < len(data):
        return 0, 0
    peak = length = 0
    while off < len(data) and data[off] != TABLE_VIBRATO_END:
        peak = max(peak, data[off] & (TABLE_VIBRATO_SIGN - 1))
        length += 1
        off += 1
        if length > 0xFF:
            return 0, 0         # ran off the end of a table with no marker
    if length < TABLE_VIBRATO_MIN_LEN or not peak:
        return 0, 0
    return length, peak


def _lfo_table_span(sid: SidFile, addr: int) -> int:
    """`max - min` of the signed LFO table at `addr` (sign-magnitude, bit
    `TABLE_VIBRATO_SIGN`), or 0 where `_read_lfo_table` reads nothing."""
    if not _read_lfo_table(sid, addr)[0]:
        return 0
    data = sid.data
    off = sid.to_offset(addr)
    values = []
    while data[off] != TABLE_VIBRATO_END:
        mag = data[off] & (TABLE_VIBRATO_SIGN - 1)
        values.append(-mag if data[off] & TABLE_VIBRATO_SIGN else mag)
        off += 1
    return max(values) - min(values)


def _find_table_vibrato(sid: SidFile, det: Detection) -> Optional[TableVibrato]:
    """The LFO vibrato of the command-table engine, or None.

    Consulted only where `_find_vibrato` found nothing, so it can rescue a
    file that vibrates not at all and never disturb one that already reads --
    the same rule find_relocation, find_init_writes and the instrument-index
    shape follow.
    """
    data = sid.data
    at = search_file(data, TABLE_VIBRATO_SHAPE)
    if at < 1:
        return None
    walk = search_file(data, TABLE_VIBRATO_LFO_SHAPE)
    if walk < 1:
        return None
    unit_shift = _table_vibrato_unit_shift(data)
    if unit_shift is None:
        return None
    # The two STAs must patch consecutive bytes -- the operand of the LDA
    # abs,Y in the walk. If they do not, this is not the routine it looks like.
    if (data[at + 32] | data[at + 33] << 8) != (data[at + 26]
                                                | data[at + 27] << 8) + 1:
        return None
    start = sid.to_address(det.instr_start)
    offset = (data[at + 1] | data[at + 2] << 8) - start
    if not 0 <= offset < det.instr_stride:
        return None
    lo = data[at + 23] | data[at + 24] << 8
    hi = data[at + 29] | data[at + 30] << 8
    count = hi - lo
    if not 1 <= count <= TABLE_VIBRATO_MAX_SHAPES:
        return None
    shapes = []
    spans = []
    bases = []
    for i in range(count):
        a, b = sid.to_offset(lo + i), sid.to_offset(hi + i)
        if not (0 <= a < len(data) and 0 <= b < len(data)):
            return None
        shapes.append(_read_lfo_table(sid, data[a] | data[b] << 8))
        spans.append(_lfo_table_span(sid, data[a] | data[b] << 8))
        bases.append((data[a] | data[b] << 8) if shapes[-1][0] else 0)
    if not any(s[0] for s in shapes):
        return None
    # `LDY cell,X` and `INC cell,X` must name one cell, or this is not the
    # walk the comment above reads.
    index_cell = data[walk + 1] | data[walk + 2] << 8
    if (data[walk + 4] | data[walk + 5] << 8) != index_cell:
        index_cell = -1
    return TableVibrato(offset, unit_shift, tuple(shapes), tuple(spans),
                        index_cell, tuple(bases))


# The status-byte fetch that tests bit 6 first, and alone. Commando $50C2
# (Last V8 $80CF is byte-for-byte the same shape):
#
#     50C2  B1 5F     LDA ($5F),Y       ; the status byte
#     50C4  9D F5 54  STA $54F5,X       ; kept raw, per voice
#     50C7  8D 02 55  STA $5502         ; ...and in a scratch cell
#     50CA  29 1F     AND #$1F
#     50CC  9D F2 54  STA $54F2,X       ; wait counter (low 5 bits)
#     50CF  2C 02 55  BIT $5502         ; V := bit 6 of the status byte
#     50D2  70 44     BVS $5118         ; set -> skip BOTH reads below
#     50D4  ...       INC / LDA $5502 / BPL ...
#     50DC  C8 B1 5F  INY / LDA ($5F),Y ; bit 7 set: the operand byte
#     50ED  C8 B1 5F  INY / LDA ($5F),Y ; the note byte
#
# --- The global-triangle vibrato -------------------------------------------
#
# A third form again, and the widest: one routine assembled unchanged into 25
# corpus files. It has neither the $78/$07 pair nor an LFO table. One_Man_and_
# his_Droid $11A0, with the whole effect being
#
#     frequency = note + phase x (semitone_at_note >> (record+5 + 1))
#
#     11A0  B9 8D 15  LDA record+5,Y
#           8D 00 15  STA shiftctr
#           F0 6F     BEQ past          ; zero -> no vibrato
#           AD 1C 15  LDA $151C         ; the GLOBAL oscillator counter
#           29 07     AND #$07
#           C9 04     CMP #$04
#           90 02     BCC +2
#           49 07     EOR #$07          ; -> 0,1,2,3,3,2,1,0
#           ...       (semitone interval at the note)
#     11C8  4A / 6E / CE / 10 F7        ; shift it right (record+5 + 1) times
#           ...       add the step `phase` times, then STA $D400/$D401
#
# Two things make it its own dialect rather than a variant. The period is
# **fixed**: `$151C` is incremented at the play routine's own entry point,
# unconditionally, and only three bits are used -- eight calls a cycle for
# every tune and every instrument. And the record byte is a bare shift count,
# so reading it through the $78/$07 split is not lossy but *wrong*: the six
# vibrato records in One_Man_and_his_Droid all hold 2, which that split reads
# as bound 0, i.e. no oscillation at all.
#
# The signature is one contiguous run from the triangle fold through the shift
# loop, operands wildcarded. It matches 25 files, every one of them a file the
# two shapes above find nothing in, and none that they do -- a clean partition,
# so it cannot disturb a file that already reads correctly.
TRIANGLE_VIBRATO_SHAPE = (
    "29 07 C9 04 90 02 49 07 8D ?? ?? BD ?? ?? 0A A8 38 "
    "B9 ?? ?? F9 ?? ?? 8D ?? ?? B9 ?? ?? F9 ?? ?? 4A 6E ?? ?? CE ?? ?? 10 F7")

# `LDA record+n,Y / STA abs / BEQ` -- the enable test whose operand names the
# byte. Read rather than assumed, the same way _find_vibrato reads its own; it
# comes out +5 in all 25.
TRIANGLE_VIBRATO_ENABLE = (0xB9, 0x8D, 0xF0)

# Play calls per full cycle: `AND #$07` over a counter stepped once per call,
# folded to 0,1,2,3,3,2,1,0.
TRIANGLE_VIBRATO_PERIOD = 8
# Peak of that triangle, so the excursion is `PEAK * (interval >> (n + 1))`.
TRIANGLE_VIBRATO_PEAK = 3
# A shift this large drives the 16-bit interval to zero, which is the player's
# own way of saying "no vibrato on this record" -- Last_V8 stores 81 and
# Human_Race 119, and no player in the family masks the byte.
TRIANGLE_VIBRATO_MAX_SHIFT = 15

# The gate: `LDA $14EF,X / AND #$1F / CMP #$08 / BCC out`. `$14EF,X` is the
# note's raw pattern status byte, stored once per note at $10A2
# (`LDA ($FD),Y / STA $14EF,X`) and never stepped, so `& $1F` is the note's
# *duration* and this is a length threshold, not a countdown: a note shorter
# than 8 of the player's frames gets no vibrato at all. See
# goatwriter._vibrato_delay for what Goattracker can and cannot express of it.
TRIANGLE_VIBRATO_GATE = 8


def _find_triangle_vibrato(sid: SidFile, det: Detection) -> Optional[int]:
    """Instrument-record offset of the shift-count byte, or None.

    Consulted only where `_find_vibrato` and `_find_table_vibrato` found
    nothing, so it can rescue a file that reads no vibrato and can never
    disturb one that reads correctly -- the same rule find_relocation and the
    instrument-index shape follow.
    """
    data = sid.data
    at = search_file(data, TRIANGLE_VIBRATO_SHAPE)
    if at < 1:
        return None
    lda, sta, beq = TRIANGLE_VIBRATO_ENABLE
    for k in range(at - 1, max(0, at - 48), -1):
        if data[k] == lda and data[k + 3] == sta and data[k + 6] == beq:
            off = sid.to_offset(data[k + 1] | data[k + 2] << 8) - det.instr_start
            if 0 <= off < det.instr_stride:
                return off
            return None
    return None


# The BVS lands at the DEC past both INY/LDA pairs, whatever bit 7 says --
# so a status byte of $C0-$FE consumes nothing but itself, where a decoder
# that honours bit 7 first reads an operand and a note it never read and
# desynchronises the rest of the pattern. 61 of 95 corpus files have this
# shape, and thirteen more spell it otherwise (`_status_bit6_bvs`); the rest
# (the digi and cmdtable engines among them) fetch differently and are not
# touched by the flag this gates.
# Delta $BEC2-$BED0: the status byte's low five bits become the counter, and
# BEFORE the bit-6 test the fetch asks whether bits 6 AND 5 are both set:
#
#     BEC2  29 1F     AND #$1F / STA counter,X
#     BEC7  AD 04 C3  LDA status
#     BECA  29 60     AND #$60
#     BECC  C9 60     CMP #$60
#     BECE  D0 03     BNE +3
#     BED0  4C 74 BF  JMP $BF74      ; advance the pattern cursor, nothing else
#
# $BF74 skips the operand read, the note read, the instrument load and the
# waveform write; the gate mask was reloaded to $FF at $BEB7 and the bit-6
# `DEC` that would close it ($BF1B) is never reached. Corpus census at v0.5.660
# (search_file over the 95 Hubbard files): Delta only.
STATUS_CONTINUE_SHAPE = "29 1F 9D ?? ?? AD ?? ?? 29 60 C9 60 D0 ?? 4C ?? ??"
STATUS_BIT6_SHAPE = "B1 ?? 9D ?? ?? 8D ?? ?? 29 1F 9D ?? ?? 2C ?? ?? 70"


# Clearing the gate and then writing 0 to *both* envelope registers -- how the
# classic players end an untied note. Commando $518B:
#
#     518B  BD F8 54  LDA wave,X
#     518E  29 FE     AND #$FE      ; drop the gate bit
#     5190  99 04 D4  STA $D404,Y
#     5193  A9 00     LDA #$00
#     5195  99 05 D4  STA $D405,Y   ; attack/decay = 0
#     5198  99 06 D4  STA $D406,Y   ; sustain/release = 0
#
# reached from $517F when the note's status bit 5 is clear and the row counter
# has run out. The envelope is destroyed, so the note stops dead and the
# record's release nibble never sounds -- see goatwriter's `cut_release`.
#
# The gate-clear has to be part of the shape. `A9 00 / STA $D405 / STA $D406`
# on its own also matches an init routine clearing the chip at startup, which
# says nothing about how notes end; it appears in 9 further files that this
# does not claim.
# Effect bit $40 is tested with `BIT cell / BVC`, not `AND #$40` -- the 6502
# idiom for bit 6, the same one STATUS_BIT6_SHAPE relies on for a pattern byte.
# That is why every scan for the bit missed it: this converter's effect-bit
# detection looks for `AND #$xx`.
#
# The cell is identified rather than assumed: it is the address the player tests
# with at least two of the bit masks whose meaning is already known, which is
# what makes it the effect byte's copy and not some other flag word.
# The masks a cell must be tested with, at least twice over, before it counts
# as an instrument effect byte. The gate is against false positives: `BIT
# addr / BVC` is a common idiom and the address only means "effect byte" if
# the player also tests it with bits whose meaning is already known.
#
# **$20 belongs here and its absence cost a listener report.** Auf Wiedersehen
# Monty tests its effect cell ($EB10) with `AND #$04` and `AND #$20`; against
# the old set that intersects to ONE mask, the cell was skipped, and the
# `BIT $EB10 / BVC` at $E7CB -- bit $40's fixed attack pitch, sitting right
# there -- went unread. Its two drum records both name note 79 ($685C, 26700)
# and the conversion played the pattern's own note instead: 51 semitones low,
# reported as "drums and perc are not there". No column could see it -- `noise`
# counts frames (96%), `nrun` compares run LENGTHS (1.00), `melody` reads the
# note name at an attack -- which is the blind spot CLAUDE.md records for a
# noise frame's pitch, here cashed in for real.
#
# Adding it is scoped rather than hopeful: over the corpus it flips
# `effect_bit40` on exactly TWO files, Auf Wiedersehen Monty and Sigma Seven,
# and both carry records with bit $40 actually SET (Monty 0 and 3, Sigma Seven
# 2). Nothing else moves.
EFFECT_KNOWN_MASKS = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20)
EFFECT_BIT40_MASK = 0x40


def _effect_cells(data: bytes) -> dict:
    """{address: set of masks} for every `LDA addr / AND #imm` on a bit mask."""
    out: dict = {}
    for i in range(len(data) - 5):
        op = data[i]
        if op in (0xAD, 0xBD, 0xB9) and data[i + 3] == 0x29:
            addr, mask = data[i + 1] | (data[i + 2] << 8), data[i + 4]
        elif op in (0xA5, 0xB5) and data[i + 2] == 0x29:
            addr, mask = data[i + 1], data[i + 3]
        else:
            continue
        if mask and not mask & (mask - 1):          # a single bit
            out.setdefault(addr, set()).add(mask)
    return out


def _find_effect_bit40(sid: SidFile) -> bool:
    """Whether this player reads effect bit $40 (43 of 95 corpus files).

    Its body writes both halves of the voice frequency from the player's own
    note table while a countdown runs -- a fixed pitch for the attack, sharing
    its counter with bit $04's attack *waveform*. See goatwriter's
    `_two_stage_entries` and H2G-CONVERSION-METHOD.md section 7.qqq.
    """
    data = sid.data
    for addr, masks in _effect_cells(data).items():
        if len(masks & set(EFFECT_KNOWN_MASKS)) < 2:
            continue
        lo, hi = addr & 0xFF, (addr >> 8) & 0xFF
        for i in range(len(data) - 4):
            if (data[i] == 0x2C and data[i + 1] == lo and data[i + 2] == hi
                    and data[i + 3] in (0x50, 0x70)):
                return True
    # The zero-page spelling, `BIT zp / BVC` (Mega_Apocalypse `$4E20 24 EC
    # 50 1F`, its effect byte copied to `$EC`), consulted only where the
    # absolute one found nothing. Required, as above, of a cell tested with
    # two known masks.
    for addr, masks in _effect_cells(data).items():
        if addr > 0xFF or len(masks & set(EFFECT_KNOWN_MASKS)) < 2:
            continue
        for i in range(len(data) - 3):
            if (data[i] == 0x24 and data[i + 1] == addr
                    and data[i + 2] in (0x50, 0x70)):
                return True
    return False


# How far past the handler's `LDA idx,Y` (or its `JMP` target) the note-table
# fetch `ASL / TAY / LDA table,Y` may sit. 37 of 43 corpus handlers jump
# straight to it; the six 16-byte-record files of Go Go Dash's family
# ($1B53) clamp the index first -- `CMP #$60 / BCC + / LDA #$03 / STA $D021 /
# LDA #$5F / +` -- and reach the same fetch 11 bytes in. Measured at
# v0.5.486; a window this size is what stops the clamp from being read as
# "no note table", which would have declined exactly the six files that have
# no `wave_program` to fall back on.
FIXED_PITCH_FETCH_WINDOW = 16


def _find_fixed_pitch_index(sid: SidFile, det: Detection) -> int:
    """File offset of the note-index array bit $40's handler reads, or -1.

    The handler, at Food Feud `$93B0` / Trans-Atlantic `$1150` / After 8
    `$1427`, is one shape in all 43 corpus files that test the bit:

        BIT effect        ; the record's +7, in the cell the player keeps it
        BVC out           ; bit 6 clear: no fixed pitch
        LDA counter,X     ; the attack countdown bit $04's waveform shares
        BEQ +             ; ran out: the pattern's own note
        DEC counter,X
        LDA idx,Y         ; <- THIS operand, Y = record offset
        JMP fetch         ; ASL / TAY / LDA table,Y / STA freqlo,X / ...

    **The operand is read out of the handler and not inferred from
    `wave_program`.** `_fixed_attack_note` used to index `det.wave_program`
    on the strength of the two agreeing in the files it was derived on, and
    that reading had two holes. Sixteen corpus files carry `$40` records and
    no byte-code wave program at all (Food Feud, Sanxion, Tarzan, Delta,
    Knucklebusters, ...), so their fixed pitch was never emitted -- Food
    Feud's voice 3 sounded 36 ties where the original has 1396. And in two
    files the arrays differ: After 8's handler reads record `+12` where
    `wave_program` is `+8`, and the trace sounds the `+12` byte (note 60,
    C-5, on every voice-2 attack) and never the `+8` one. Where both exist
    they agree in 26 of 27 (Powerplay Hockey was a second disagreement
    until `find_wave_program` was scoped to the selected engine; its two
    engines' arrays are $3C00 and $4A08, and a file-wide scan handed the
    $4A00 engine the $3BA0 copy's); the handler is what the player runs,
    so it is what this returns and `wave_program` is only ever the fallback.

    **Anchored on the effect cell `_effect_byte_address` names**, i.e. on
    the instrument table detection settled on, never file-wide. Powerplay
    Hockey carries two copies of the player and a file-wide scan returns
    whichever handler comes first; anchored, the operand resolves against
    the selected copy's own records (`$4A08` = its `$4A00` table `+8`).

    Declined, returning -1, unless the fetch the handler jumps to indexes
    the same table `find_freq_table` finds -- the table `_freq_table_note`
    decodes the byte through -- and the array lies inside the file across
    every record in use. Over the corpus neither guard declines a file
    (43 of 43 read); they are there for the file that is not in the corpus.
    """
    found = _effect_byte_address(sid, det)
    if not found or det.instr_start < 0:
        return -1
    addr, zp = found
    data = sid.data
    # Two spellings of `BIT effect`, two instruction lengths; the handler's
    # remaining bytes are the same after either.
    heads = ((bytes((0x24, addr)),) if zp
             else (bytes((0x2C, addr & 0xFF, (addr >> 8) & 0xFF)),))
    table = find_freq_table(sid)
    if table is None:
        return -1
    for head in heads:
        n = len(head)
        for i in range(len(data) - n - 14 - FIXED_PITCH_FETCH_WINDOW):
            if data[i:i + n] != head or data[i + n] not in (0x50, 0x70):
                continue
            j = i + n + 2
            # LDA abs,X / BEQ / DEC abs,X (same cell) / LDA abs,Y
            if (data[j] == 0xBD and data[j + 3] == 0xF0
                    and data[j + 5] == 0xDE
                    and data[j + 1:j + 3] == data[j + 6:j + 8]
                    and data[j + 8] == 0xB9):
                idx = data[j + 9] | data[j + 10] << 8
                tail = j + 11
            # The zero-page counter, consulted only where the absolute
            # spelling did not match: LDA zp,X / BEQ / DEC zp,X / LDA abs,Y
            # (Mega_Apocalypse `$4E24 B5 E0 F0 08 D6 E0 B9 A3 54`).
            elif (data[j] == 0xB5 and data[j + 2] == 0xF0
                    and data[j + 4] == 0xD6 and data[j + 1] == data[j + 5]
                    and data[j + 6] == 0xB9):
                idx = data[j + 7] | data[j + 8] << 8
                tail = j + 9
            else:
                continue
            if data[tail] == 0x4C:
                tail = sid.to_offset(data[tail + 1] | data[tail + 2] << 8)
            if not 0 <= tail < len(data):
                continue
            window = data[tail:tail + FIXED_PITCH_FETCH_WINDOW]
            fetch = bytes((0x0A, 0xA8, 0xB9, table.addr & 0xFF,
                           (table.addr >> 8) & 0xFF))
            if fetch not in window:
                continue                # the index is not a note in that table
            off = sid.to_offset(idx)
            span = max(det.instr_used, 0) * det.instr_stride
            if not (0 <= off and off + span <= len(data)):
                continue
            return off
    return -1


@dataclass
class PitchSeq:
    """Effect bit $10: `note = played note + seq[phase]`, in semitones.

    Read at Trans-Atlantic $0BBB, and the shape is in 34 of 95 corpus files --
    as widespread as the two-stage attack:

        LDA effect / AND #$10 / BEQ out
        LDA index,Y / ASL / TAY          ; the record's own byte, doubled
        LDA pairs,Y   / STA base+1       ; copy this instrument's two offsets
        LDA pairs+1,Y / STA base+2
        LDY phase                        ; a GLOBAL counter, not per note
        CLC / LDA note,X / ADC base,Y    ; the played note plus this step
        ASL / TAY / LDA freqtbl,Y ...    ; and out through the note table

    So `seq[0]` is the byte at `base`, which nothing ever writes -- 0 in every
    file checked, i.e. "the played note" -- and `seq[1]`/`seq[2]` are the
    instrument's own pair. Trans-Atlantic's records 0 and 3 both hold `18 00`:
    the note, two octaves up, the note, on a three-frame cycle. That is 1175 and
    637 of the original's pitch reversals, against 31 and 16 in a conversion that
    emitted none of it.

    `index` is the same array `wave_program` names and `_fixed_attack_note`
    reads -- a pointer low byte under bit $08, a note index under $40 and a
    sequence index under $10. One cell, three meanings, chosen by the bit.

    The phase is global and a Goattracker wavetable always restarts at the note,
    so the emitted arpeggio's phase can sit up to `steps - 1` frames off the
    player's. On a three-frame cycle that is inaudible; it is recorded because it
    is a real difference and not a rounding.

    **The block has four spellings and `PITCH_SEQ_SHAPES` carries them all**;
    see the constants below for which instruction differs in each. What is
    NOT matched, and why, because "the player has no such block" and "the
    shape missed it" are indistinguishable from the outside:

    - Kings_of_the_Beach_intro `$1011` has the phase load and the base add but
      **no per-instrument pair copy at all** -- `$126B` holds a static
      `00 0C 18`, nothing in the file writes `$126C`/`$126D`, and there is no
      index array. `PitchSeq` cannot say "the same three steps for every
      record" (`goatwriter._pitch_seq_notes` reads `pairs + 2 * index`), so
      matching it here would need a writer change too.
    - ACE_II `$E3F7` and Ricochet `$9421` copy **one** pair byte and never
      load the phase, so their `ADC base,Y` runs with `Y = 2 * index` -- a
      constant transpose per record, not an oscillation. Neither appears in
      `VIBRATO.md`'s `pitchseq` rows.
    - International_Karate and Formula_1_Simulator contain **no `AND #$10`
      at all**; their effect cell ($B2F7 / $C4F7) is tested only against
      `$01`, `$02`, `$04`, `$08`, and then `LSR x4` -- the high nibble is
      bit $04's arpeggio *depth*, so a record's `$55` means "arp, depth 5"
      and its bit 4 is a magnitude bit, not a flag.
    """

    index: int                  # offset of the per-instrument index array
    pairs: int                  # offset of the pair table, indexed by 2 x index
    base: int                   # offset of seq[0]; seq[1..] follow it
    steps: int = 3
    # Frames the phase holds each step. Food_Feud ($93FB) steps its phase
    # cell through a divider -- `DEC $955E / BPL / LDA #$03 / STA $955E`
    # immediately before the phase's own `DEC $955D` -- so the phase moves
    # once every FOUR frames, not every frame; read as the reload plus one,
    # 1 where there is no divider (the other 35 corpus files with the block).
    frames_per_step: int = 1


# Everything up to and including the `CLC` is the same in every file that has
# the block: the gate, the per-instrument index, the two pair copies, the
# global phase load. 25 bytes, and the three operand offsets below index into
# it, so they hold for every spelling of what follows.
PITCH_SEQ_HEAD = ("29 10 F0 ?? B9 ?? ?? 0A A8 B9 ?? ?? 8D ?? ?? "
                  "B9 ?? ?? 8D ?? ?? AC ?? ?? 18")
# `LDA note,X` -- the played note. 33 corpus files address it absolutely; Mega
# Apocalypse keeps its note bytes in **zero page** ($4E0D: `LDA $B9,X`), which
# is two bytes where `LDA abs,X` is three. Same class as `SPEED_GATE_IMM`: the
# spelling changes an instruction *length*, so it moves the `BEQ` offset in
# front of it and every operand behind it at once, and one fixed shape can
# match neither. See CLAUDE.md's note on § 7.eeeee.
PITCH_SEQ_NOTE_LOADS = ("BD ?? ??", "B5 ??")
# `ADC base,Y`, then out through the note table. Food_Feud ($9382) subtracts
# its own note-table origin between the two -- `SEC / SBC #$30` -- where the
# other files go straight to `ASL / TAY`. It is a third addend on the same
# sum, not a different mechanism: index, both pair copies, the phase and the
# base add are all present and at the same offsets.
PITCH_SEQ_TAILS = ("0A A8", "38 E9 ?? 0A A8")
PITCH_SEQ_AT_INDEX = 5          # operand offsets within the shape
PITCH_SEQ_AT_PAIRS = 10
PITCH_SEQ_AT_PHASE = 22
PITCH_SEQ_STEPS = 3             # the default when the reload cannot be read

# The head is 25 bytes; `base` is the operand of the `ADC` one byte past the
# note load, so its offset is derived from that load's length rather than
# counted by hand -- four combinations cannot then disagree about it.
_PITCH_SEQ_HEAD_LEN = 25


def _pitch_seq_shapes() -> "list[tuple[str, int]]":
    """(shape, offset of the ADC's operand) for every spelling, canonical first.

    Order matters: the absolute-note / bare-tail spelling is what 33 of the 34
    files already detected carry, so trying it first means a widened search
    cannot move a match that already reads correctly -- the same rule as
    `find_relocation`, `find_init_writes` and `INSTRUMENT_INDEX_SHAPE`.
    """
    out = []
    for load in PITCH_SEQ_NOTE_LOADS:
        load_len = len(load.split())
        for tail in PITCH_SEQ_TAILS:
            out.append((f"{PITCH_SEQ_HEAD} {load} 79 ?? ?? {tail}",
                        _PITCH_SEQ_HEAD_LEN + load_len + 1))
    return out


PITCH_SEQ_SHAPES = _pitch_seq_shapes()
PITCH_SEQ_SHAPE = PITCH_SEQ_SHAPES[0][0]        # the canonical spelling
PITCH_SEQ_AT_BASE = PITCH_SEQ_SHAPES[0][1]


def _pitch_seq_divider(data: bytes, reload_at: int) -> int:
    """Frames per phase step: the divider's reload plus one, or 1 if none.

    Food_Feud's play routine ($93FB-$940C) steps the phase cell through a
    second countdown that sits IMMEDIATELY before the phase's own reload:

        93FB  DEC $955E / BPL $940F        ; the divider
        9400  LDA #$03  / STA $955E        ;   reloads to 3 -> 4 frames a step
        9405  DEC $955D / BPL $940F        ; the phase, stepped once per reload
        940A  LDA #$01  / STA $955D

    so the phase moves once every four frames and an emitter holding each step
    one frame arpeggiates four times too fast (voice 2: 7837 ties against the
    original's 5139). The other 35 corpus files with the block have `DEX /
    BMI / JMP` in front of the phase reload -- the voice loop's exit -- and
    read 1 here; the census is in tests/test_pitch_seq_shapes.py.

    Two spellings, because the cell's addressing mode sets the instruction
    length and therefore where the block starts relative to the reload:
    absolute `CE ll hh 10 rr A9 m 8D ll hh` is ten bytes, zero-page
    `C6 zz 10 rr A9 m 85 zz` is eight. The store must name the cell the
    `DEC` named -- a `DEC x / BPL / LDA # / STA y` is some other countdown.
    Only Food_Feud's absolute form occurs in the corpus; the zero-page one is
    carried for the same reason `PITCH_SEQ_NOTE_LOADS` carries `B5 ??`.
    """
    j = reload_at - 10
    if (j >= 0 and data[j] == 0xCE and data[j + 3] == 0x10
            and data[j + 5] == 0xA9 and data[j + 7] == 0x8D
            and data[j + 8] == data[j + 1] and data[j + 9] == data[j + 2]):
        return data[j + 6] + 1
    j = reload_at - 8
    if (j >= 0 and data[j] == 0xC6 and data[j + 2] == 0x10
            and data[j + 4] == 0xA9 and data[j + 6] == 0x85
            and data[j + 7] == data[j + 1]):
        return data[j + 5] + 1
    return 1


def _find_pitch_seq(sid: SidFile) -> Optional[PitchSeq]:
    """The bit-$10 arpeggio's three tables, or None."""
    data = sid.data
    for shape, at_base in PITCH_SEQ_SHAPES:
        at = search_file(data, shape)
        if at >= 1:
            break
    else:
        return None

    def operand(k: int) -> int:
        return data[at + k] | (data[at + k + 1] << 8)

    phase = operand(PITCH_SEQ_AT_PHASE)
    # `DEC phase / BPL + / LDA #steps-1 / STA phase` closes the play routine, so
    # the immediate is one less than the cycle length. Read rather than assumed;
    # the constant only stands in where the reload is not found.
    steps = PITCH_SEQ_STEPS
    frames_per_step = 1
    lo, hi = phase & 0xFF, (phase >> 8) & 0xFF
    for i in range(len(data) - 9):
        if (data[i] == 0xCE and data[i + 1] == lo and data[i + 2] == hi
                and data[i + 3] == 0x10 and data[i + 5] == 0xA9
                and data[i + 7] == 0x8D and data[i + 8] == lo):
            steps = data[i + 6] + 1
            frames_per_step = _pitch_seq_divider(data, i)
            break
    seq = PitchSeq(index=sid.to_offset(operand(PITCH_SEQ_AT_INDEX)),
                   pairs=sid.to_offset(operand(PITCH_SEQ_AT_PAIRS)),
                   base=sid.to_offset(operand(at_base)),
                   steps=max(2, steps),
                   frames_per_step=max(1, frames_per_step))
    if min(seq.index, seq.pairs, seq.base) < 0:
        return None
    return seq


ENVELOPE_CUT_SHAPES = (
    "29 FE 99 04 D4 A9 00 99 05 D4 99 06 D4",
    "29 FE 9D 04 D4 A9 00 9D 05 D4 9D 06 D4",
)


# A fallback spelling, consulted only where the two above match nothing: the
# gate-clear is followed by a `LDA abs,X / BNE +8` guard before the same zeroing
# (Commodore_64_Music_Examples only in the corpus). The guard is dead: the code is
# reached only when the row counter `$1412,X` is 0 (`LSR / CMP` equal), so the
# `BNE` never branches and every note end zeroes AD/SR (675/529/493 of 675/529/493
# note ends on the three voices, traced at v0.5.581).
#
# A second fallback: the gate-clear masks with a per-voice cell instead of `#$FE`
# (`LDA mask,X / AND cell,X / STA $D404,Y / LDA #0 / STA $D405,Y / STA $D406,Y`,
# Ninja $C974-$C97F, reached when the note's row counter `$CC25,X` is 0). Ninja
# only in the 89-file corpus; its records carry release nibble of $A (AD$38 SR$0A, AD$08 SR$3A) that
# never sound in the original, which writes $0000 to AD/SR at every note end.
ENVELOPE_CUT_FALLBACK_SHAPES = (
    "29 FE 99 04 D4 BD ?? ?? D0 08 A9 00 99 05 D4 99 06 D4",
    "3D ?? ?? 99 04 D4 A9 00 99 05 D4 99 06 D4",
)


def find_envelope_cut(sid: SidFile) -> bool:
    """Whether this player zeroes AD and SR when a note ends (34 files)."""
    if any(search_file(sid.data, sh) >= 1 for sh in ENVELOPE_CUT_SHAPES):
        return True
    return any(search_file(sid.data, sh) >= 1
               for sh in ENVELOPE_CUT_FALLBACK_SHAPES)


# `LDA stored,X / AND gatemask,X / STA $D404,Y` -- the write of a voice's
# stored waveform into the SID. The first operand names the per-voice cell;
# 50 corpus files carry the shape. See goatwriter.py's Saboteur II/Shockway
# Rider transcript for the same idiom read in its full context.
STORED_WAVE_SHAPE = "BD ?? ?? 3D ?? ?? 99 04 D4"

# Absolute stores, all three bytes wide. An indexed store still names the
# table base in its operand, which is what the cell scan matches on.
_STORE_OPCODES = (0x8D, 0x9D, 0x99, 0x8E, 0x8C)


def find_stored_wave_cell(sid: SidFile) -> Optional[int]:
    """C64 address of the per-voice stored-waveform table, or None."""
    at = search_file(sid.data, STORED_WAVE_SHAPE)
    if at < 0:
        return None
    return sid.data[at + 1] | (sid.data[at + 2] << 8)


def find_stored_wave_store(sid: SidFile, cell: int) -> Optional[int]:
    """C64 address of the lowest-addressed store into the cell, or None.

    Every corpus instance is an `STA abs,X` sitting in a run of consecutive
    stores that blanks a whole set of per-voice tables. Which run, and when it
    executes, is exactly what is NOT statically decidable here -- see
    PRE_INSTRUMENT_SILENCE.
    """
    data = sid.data
    for i in range(1, len(data) - 2):
        if data[i] in _STORE_OPCODES:
            addr = data[i + 1] | (data[i + 2] << 8)
            if cell <= addr <= cell + 2:
                return sid.to_address(i)
    return None


# Player builds that park silence in the stored-waveform cell before a voice's
# first instrument is named, so a note reaching the SID before then sounds
# NOTHING. Keyed on (cell address, clearing store address) -- two numbers read
# out of the file's own bytes, so the key names the PLAYER BUILD rather than
# the file: the five corpus files sharing $1A43/$104B and the two sharing
# $1654/$103B each share one key and one verdict, and no key in the population
# of 50 spans both verdicts.
#
# **THIS TABLE IS A MEASUREMENT, NOT A DERIVATION, AND THAT IS DELIBERATE.**
# Four routes to deriving the flag were each scored against this same ground
# truth and each refuted: four cheap static rules (the cell's file image being
# zero catches 4 of 20 with 14 false positives; the store sitting within $30 of
# load_addr catches 14 of 20 with 8); an init interpreter, which turned out to
# be a constant classifier -- init reaches the store on 0 of the 20, so the
# clearing is on the PLAY path; a play interpreter, 6 decided of 20, blocked
# because at least six of these files install their own IRQ and carry no
# `playAddress` at all; and the value the store writes, which is set far
# upstream -- 49 of the 50 have no `LDA #imm` within twelve bytes of the store.
# The value is `$08`, the test bit with every waveform bit clear, NOT `$00`;
# calling it "clearing" is a convenience, and reading it as a zero test is what
# cost one of those four attempts its run.
#
# The instrument that HAS been right every time is ablation: NOP the store,
# re-trace, and compare. `tests/test_pre_instrument.py` re-runs that ablation
# for the two ENDPOINTS on every suite run -- Bangkok, which must still clear,
# and Delta, which must still not -- so a drift in the locator or in either
# verdict fails loudly. It does NOT re-ablate all fifty: that is 100 traces,
# and the sweep that produced the table is a probe rather than a test. Read
# the twenty entries below as measured on 2026-08-31 at v0.5.434 and checked
# at two points since, not as continuously verified.
#
# The population was 50 files when this was taken, and the previous sweep of
# the same idiom reported 44 with a 20/24 split. The CLEARS set is 20 in both
# readings and the six extra files all fall on the "does not" side, so the
# discrepancy is in the population count rather than in any verdict -- but it
# is unexplained, and a re-sweep that finds a 21st clearing file should be
# believed over this comment.
PRE_INSTRUMENT_SILENCE = frozenset({
    (0xE924, 0xE42A),   # Auf_Wiedersehen_Monty
    (0x85B8, 0x802A),   # Bangkok_Knights
    (0xC2F8, 0xBE06),   # Delta
    (0x9520, 0x902F),   # Food_Feud
    (0x9415, 0x9094),   # Kings_of_the_Beach_ingame
    (0x1228, 0x0CAA),   # Kings_of_the_Beach_intro
    (0xE4FA, 0xE029),   # Nemesis_the_Warlock
    (0x959E, 0x902A),   # Nineteen
    (0xCC2B, 0xC945),   # Ninja
    (0x1193, 0x0C41),   # One_on_One_Jordan_vs_Bird
    (0xF94E, 0xF42D),   # Pandora
    (0xB51F, 0xB028),   # Sanxion
    (0xF1FA, 0xED28),   # Shockway_Rider
    (0x8461, 0x802E),   # Sigma_Seven
    (0x4B00, 0x45A5),   # Skate_or_Die_intro
    (0xC441, 0xC02F),   # Thanatos
    (0x0D5E, 0x0824),   # Trans-Atlantic_Balloon_Challenge
    (0xE8EE, 0xE456),   # W_A_R
    (0x0CE7, 0x0838),   # W_A_R_Preview
    (0x34F1, 0x302A),   # Wiz
})


def find_pre_instrument_silence(sid: SidFile) -> bool:
    """Whether a note before its voice's first instrument sounds nothing.

    False for a player not in the table, which is the safe direction: the
    conversion then keeps the note it already emitted, exactly as every
    version before this one did.
    """
    cell = find_stored_wave_cell(sid)
    if cell is None:
        return False
    store = find_stored_wave_store(sid, cell)
    if store is None:
        return False
    return (cell, store) in PRE_INSTRUMENT_SILENCE


# `LDA status,X / AND #$20 / BNE skip / LDA counter,X / BNE skip` -- the two
# guards in front of the note-end gate-off. The first is status bit 5, the tie
# `_build_raw_pattern` has read for as long as `tie` has existed; the second is
# the one this shape exists for.
GATE_HOLD_SHAPE = "BD ?? ?? 29 20 D0 ?? BD ?? ?? D0 ??"
GATE_HOLD_COUNTER = 8       # offset of the second LDA's operand low byte
# `DEC counter,X / BMI fetch-next` -- the sequencer whose underflow is what
# makes a zero-`wait` event skip the guard above. Anchored on the *same* cell.
GATE_HOLD_DEC = "DE {lo} {hi} 30"
# How far back from that DEC to look for the row clock's own bypass branch.
# Saboteur_II's two are 20 and 12 bytes before it; Human_Race's is 12.
GATE_HOLD_CLOCK_WINDOW = 40
GATE_HOLD_BRANCHES = (0x10, 0x30, 0x50, 0x70, 0x90, 0xB0, 0xD0, 0xF0)
# A second spelling of the counter guard, consulted only where
# GATE_HOLD_SHAPE matches nothing. Commodore_64_Music_Examples:
#
#     1219  BD 15 14  LDA $1415,X    ; status
#     121C  29 20     AND #$20
#     121E  D0 1E     BNE $123E      ; bit 5 set    -> no gate-off
#     1220  BD 12 14  LDA $1412,X    ; the counter
#     1223  4A        LSR A
#     1224  DD 12 14  CMP $1412,X    ; c >> 1 == c only for c == 0
#     1227  D0 15     BNE $123E      ; not zero yet -> no gate-off
#
# Same question, "is the counter zero", asked without a flag-setting load.
# The cell must be the same at +8 and +12 (otherwise the compare is of two
# different things) and both BNEs must skip to the same place.
GATE_HOLD_LSR_SHAPE = "BD ?? ?? 29 20 D0 ?? BD ?? ?? 4A DD ?? ?? D0 ??"
GATE_HOLD_LSR_CMP = 12      # offset of the CMP's operand low byte
GATE_HOLD_LSR_BNE = 14      # offset of the second BNE
# A third spelling, consulted only where BOTH spellings above match nothing:
# the status byte read from zero page (`LDA zp,X`, two bytes), so every offset
# after it is one less. Spellbound, the only corpus file it arms:
#
#     E18D  B5 C7     LDA $C7,X      ; status
#     E18F  29 20     AND #$20
#     E191  D0 14     BNE $E1A7      ; bit 5 set    -> no gate-off
#     E193  BD CA E4  LDA $E4CA,X    ; the counter
#     E196  D0 0F     BNE $E1A7      ; not zero yet -> no gate-off
#     E198  B5 CA     LDA $CA,X / AND #$FE / STA $D404,Y ; gate off
#
# with `E07E DEC $E4CA,X / BMI $E08C / JMP $E182` the sequencer, and the row
# clock's bypass `E072 BNE $E089` -> `JMP $E1A7`: past the gate-off, so a
# zero-`wait` event keeps its gate (Human_Race's case, not Saboteur_II's).
# Bangkok_Knights carries this spelling too but also the first one, which
# is what it reads -- and why this one is a fallback.
GATE_HOLD_ZP_SHAPE = "B5 ?? 29 20 D0 ?? BD ?? ?? D0 ??"
GATE_HOLD_ZP_COUNTER = 7    # offset of the counter LDA's operand low byte


def _rel_target(data: bytes, at: int) -> int:
    """File offset a two-byte relative branch at `at` jumps to."""
    op = data[at + 1]
    return at + 2 + (op - 256 if op > 127 else op)


def find_gate_hold(sid: SidFile) -> bool:
    """Whether a zero-`wait` event in this player ties into the next note.

    The players end a note like this (Human_Race; Saboteur_II is the same
    routine at $F08F and $F1BF):

        09E4  DE AD 0D  DEC $0DAD,X    ; counter = the event's status & $1F
        09E7  30 09     BMI $09F2      ; underflowed -> fetch the next event
        09E9  4C D3 0A  JMP $0AD3      ; else -> the hold path

        0AD6  BD B0 0D  LDA $0DB0,X    ; the event's status byte
        0AD9  29 20     AND #$20
        0ADB  D0 15     BNE $0AF2      ; bit 5 set    -> no gate-off
        0ADD  BD AD 0D  LDA $0DAD,X    ; the counter, after the DEC
        0AE0  D0 10     BNE $0AF2      ; not zero yet -> no gate-off
        0AE2  BD B3 0D  LDA $0DB3,X / AND #$FE / STA $D404,Y

    The gate-off is on the hold path *only*. A `wait` of 0 loads the counter
    with 0, the first DEC underflows, BMI is taken, and the hold path is never
    executed -- so the note ends with the gate still open and the next note
    sounds no attack, exactly as bit 5 makes it do on purpose.

    **That is not the whole routine, and the half that was missing is what
    tells these two players apart.** Both are called every frame and advance a
    row only when a clock cell reaches its reload value; on the calls in
    between, neither reaches the `DEC`. What they do instead is the
    discriminator, and it is one branch target -- reached, in Saboteur_II, by
    two separate branches:

        Human_Race   09D5  CMP $0DCF        09D8  D0 15  BNE $09EF -> JMP $0AF2
        Saboteur_II  F080  CMP $F576        F083  D0 0F  BNE $F094 -> JMP $F1BC
                     F078  LDA $F577        F07B  F0 17  BEQ $F094 -> JMP $F1BC

    `CMP abs` is a 3-byte instruction, so $F080 is only the `CMP`'s own
    address -- the branch opcode that actually does the skipping sits three
    bytes later, at $F083. And Saboteur_II reaches $F094 twice over: the `BNE`
    at $F083 tests the `CMP $F576` just above it, and a second guard, a `BEQ`
    at $F07B, tests an unrelated `LDA $F577` three bytes before that. Both
    reach the identical target, which is exactly the "both guards must skip to
    the same place" condition the scan below checks for -- it walks the window
    in front of the `DEC` for *any* branch opcode landing on the hold path or
    its bypass, so it finds both without either address being hard-coded.

    $0AF2 is the address *both* of Human_Race's guards skip to -- the row
    clock's bypass lands past the gate-off, so a zero-`wait` note really does
    keep its gate. $F1BC is three bytes *before* Saboteur_II's `LDA status,X`:
    its bypass lands inside the test, with the counter still sitting at 0, so
    the gate shuts on the very next call the clock does not tick. The player
    memory confirms it frame by frame (`siddump -wf566,f557,f55a`, subtune 0):
    voice 0's mask cell $F566 reads `FF FE / FF FE / FF FE` across the
    zero-`wait` arpeggio of pattern entry 20, one gate-off per note.

    So the criterion is: the bypass branch must NOT reach the hold path. Where
    it does, this returns False and the zero-`wait` rule stays off -- forcing
    it on takes Saboteur_II's melody 98% -> 69% and its `retrig` 1.00 -> 0.72.

    Guards against matching the shapes by accident. The counter the second
    `LDA` reads must be the cell some `DEC abs,X / BMI` decrements -- `AND
    #$20 / BNE` on its own is in 78 of the 83 convertible corpus files and
    identifies nothing on its own, which is the "identify the cell before
    trusting a hit" rule. The two `BNE`s must skip to the same place, since
    the shape only means what it says when both guards bypass the same code.
    And the bypass scan is anchored on the located `DEC` and bounded to the
    40 bytes in front of it rather than run over the file.

    GATE_HOLD_LSR_SHAPE (Commodore_64_Music_Examples' `LDA c,X / LSR A / CMP
    c,X / BNE`) is read only where GATE_HOLD_SHAPE matches nothing at all, so
    it can arm a file that read no guard and never disturbs one that did.
    GATE_HOLD_ZP_SHAPE (Spellbound's `LDA zp,X` status) is read only where
    neither of those matches anything, on the same terms.
    """
    data = sid.data
    if search_file(data, GATE_HOLD_SHAPE) > -1:
        # Both guards must skip to the same place.
        return _gate_hold_verdict(sid, GATE_HOLD_SHAPE, lambda i: (
            _rel_target(data, i + 5) == _rel_target(data, i + 10)))
    if search_file(data, GATE_HOLD_LSR_SHAPE) > -1:
        # The LSR/CMP spelling: the same cell twice, both BNEs to one place.
        return _gate_hold_verdict(sid, GATE_HOLD_LSR_SHAPE, lambda i: (
            data[i + GATE_HOLD_COUNTER:i + GATE_HOLD_COUNTER + 2]
            == data[i + GATE_HOLD_LSR_CMP:i + GATE_HOLD_LSR_CMP + 2]
            and _rel_target(data, i + 5)
            == _rel_target(data, i + GATE_HOLD_LSR_BNE)))
    # The zero-page status spelling: both BNEs to one place, one byte in.
    return _gate_hold_verdict(sid, GATE_HOLD_ZP_SHAPE, lambda i: (
        _rel_target(data, i + 4) == _rel_target(data, i + 9)),
        counter=GATE_HOLD_ZP_COUNTER)


def _gate_hold_verdict(sid: SidFile, shape: str, guards,
                       counter: int = GATE_HOLD_COUNTER) -> bool:
    """find_gate_hold's walk over one spelling of the guard pair.

    `guards(i)` is the spelling's own same-place check on a match at `i`;
    the counter cell is read at `counter` (GATE_HOLD_COUNTER in the two
    absolute-status spellings), and the DEC/BMI/JMP plus row-clock bypass
    check below is shared.
    """
    data = sid.data
    at = 0
    while True:
        i = search_file(data[at:], shape)
        if i <= -1:
            return False
        i += at
        at = i + 1
        if not guards(i):
            continue
        lo, hi = data[i + counter], data[i + counter + 1]
        dec = GATE_HOLD_DEC.format(lo=f"{lo:02X}", hi=f"{hi:02X}")
        d = search_file(data, dec)
        if d <= -1:
            continue
        # `DEC counter,X / BMI fetch` -- the hold path is the instruction
        # after the BMI, and it is a JMP in every player carrying the shape.
        jmp = d + 5
        if jmp + 2 >= len(data) or data[jmp] != 0x4C:
            continue
        hold = sid.to_offset(_addr16(data, jmp + 1, jmp + 2))
        # Does the row clock's bypass reach the gate-off test? If it does, a
        # zero-`wait` event is gated off on the next call and does not tie.
        lo_w = max(0, d - GATE_HOLD_CLOCK_WINDOW)
        bypass = any(data[p] in GATE_HOLD_BRANCHES
                     and _rel_target(data, p) in (jmp, hold)
                     for p in range(lo_w, d))
        return not bypass


# `LDA duration,X / AND #$1F / CMP #imm / BCC out` -- the per-note length gate
# in front of the global-triangle oscillator. It sits at a fixed +56 bytes from
# TRIANGLE_VIBRATO_SHAPE's match in all 25 corpus files that have the engine,
# which is why this reads one place rather than scanning: each player has a
# *second* gate on the same duration cell 377 bytes further on, guarding an
# unrelated effect, and a scan picks up whichever comes first.
TRIANGLE_GATE_SHAPE = "BD ?? ?? 29 1F C9 ?? 90"
TRIANGLE_GATE_DELTA = 56
TRIANGLE_GATE_IMMEDIATE = 6       # offset of the CMP operand within the shape


def _find_triangle_gate(sid: SidFile, at: int) -> Optional[int]:
    """The threshold `CMP #imm` this player compares the note duration against.

    `TRIANGLE_VIBRATO_GATE` was read from one file and is right for 20 of the
    25: the other five compare against 6 (Commando), 5, 4, 4 and 2. Commando's
    matters most, because assuming 8 there gated the vibrato onto notes of 8
    stored units where the player wants 6 -- and 6 is checkable against the
    trace, since it selects exactly the 31 notes of GT 1 the original is
    measured to vibrate.

    Read at the fixed delta rather than searched for; see TRIANGLE_GATE_SHAPE.
    """
    if at < 1:
        return None
    k = at + TRIANGLE_GATE_DELTA
    if match_at(sid.data, k, TRIANGLE_GATE_SHAPE):
        return sid.data[k + TRIANGLE_GATE_IMMEDIATE]
    return None


# --- The note re-assert, and why a drum returns to base --------------------
#
# **The bit-$01 drum block never restores anything.** Last V8 $8309 and
# Commando $52FA are the same twenty-five instructions modulo relocation
# (byte-identical but for the address operands), and both only ever write the
# swept value:
#
#     832A  BD 2A 85  LDA freqhi,X
#     832D  DE 2A 85  DEC freqhi,X      ; the sweep *is* a decrement of the
#     8330  99 01 D4  STA $D401,Y       ; voice's own running frequency
#
# So "does the drum come back to the note's pitch" cannot be a property of
# that block, and it is not a property of the player either: Last V8's record
# 0 returns on all 141 of its notes while records 9 and 10, in the same file
# and the same player, park on all 12 of theirs.
#
# What restores it sits *earlier* in the same per-call pass -- the vibrato
# routine, whose last act is to write the note's frequency straight out of the
# player's own note table. Last V8 $81FD:
#
#     81FD  B9 3B 84  LDA notetbl,Y     ; the note's OWN frequency, reloaded
#     8200  8D 1D 85  STA scratchlo     ; every call
#     8203  B9 3C 84  LDA notetbl+1,Y
#     8206  8D 1E 85  STA scratchhi
#     ...   (fold the global triangle, add `phase` steps of the interval)
#     822E  AC FE 84  LDY voice
#     8231  AD 1D 85  LDA scratchlo
#     8234  99 00 D4  STA $D400,Y
#     8237  AD 1E 85  LDA scratchhi
#     823A  99 01 D4  STA $D401,Y       ; <- the re-assert
#
# The drum block runs after it, so while the drum is sweeping the drum's write
# wins; on the calls its guards switch it off, this write is what stands, and
# the voice snaps back to the note. **And the whole block is gated on the
# record's vibrato byte being nonzero** -- Last V8 $81C6:
#
#     81C6  B9 A6 85  LDA record+5,Y
#     81C9  8D 19 85  STA shiftctr
#     81CC  F0 6F     BEQ $823D         ; zero -> past the stores as well
#
# A record with a zero there gets no re-assert at all, and its drum parks
# wherever the sweep left it. That is the entire difference, and it is exact
# on the corpus: over the 27 files whose player has the drum, taking only
# records whose envelope pair is claimed by no other record (a shared pair
# compares two instruments -- Bump Set Spike's record 14 shares $090A with
# record 1's octave arpeggio, and all 137 of its apparent "returns" are record
# 1's), **every one of the 328 returning notes belongs to a record with a
# nonzero byte here, and not one of the 1263 notes played by a record with a
# zero returns.** Measured on the originals with siddump, -t60, at each file's
# own start subtune, and confirmed for two further files by sweeping every
# subtune: Geoff Capes' record 11 ($01) and record 6 ($03) return where its
# records 8 and 12 ($00) park, and Gerry the Germ's record 21 ($02) returns on
# all 125 while its records 9, 12 and 22 ($00) park on all 172.
#
# The store is what the signature anchors on, because the store is the claim.
NOTE_REASSERT_TAIL = "AC ?? ?? AD ?? ?? 99 00 D4 AD ?? ?? 99 01 D4"
NOTE_REASSERT_TAIL_LEN = 15

# The two spellings of "if this record byte is zero, skip the block". They are
# one idiom in two addressing dialects, exactly like VIBRATO_SHAPES:
#
#     Last V8 $81C6   B9 A6 85  8D 19 85  F0 6F         LDA/STA/BEQ past
#     Warhawk $11E7   B9 3C 16  D0 03  4C A3 12         LDA/BNE +3/JMP past
#
# 24 corpus files take the first and 9 the second, and the *target* is checked
# against the store rather than assumed: a branch that lands short of it would
# skip the oscillator and still write the note, which is a different routine.
NOTE_REASSERT_GATE_BEQ = (0xB9, 0x8D, 0xF0)
NOTE_REASSERT_GATE_JMP = (0xB9, 0xD0, 0x03, 0x4C)
# How far back from the store the gate may sit. The census is two tight
# clusters and nothing between them: 103-104 bytes for all 24 files taking the
# BEQ spelling and 171-173 for all 9 taking the JMP one. 200 covers both with
# room, and the branch-target check below is what actually rejects a wrong
# match -- in all 33 the target is the byte after the last store, exactly.
NOTE_REASSERT_BACK = 200


def _find_note_reassert(sid: SidFile, det: Detection) -> Optional[int]:
    """Record offset of the byte enabling the per-call note re-assert, or None.

    Anchored on the pair of stores rather than on any one vibrato dialect, so
    it says what it means: *this player writes the note's own frequency to
    $D400/$D401 every call unless this record byte is zero*. Returns None
    where no such gated store is found -- an under-read, never a wrong one,
    the same rule `find_relocation` and `_find_vibrato` follow, and the safe
    direction here because None means "the drum parks", which is what every
    unmatched corpus file measures.
    """
    data = sid.data
    at = search_file(data, NOTE_REASSERT_TAIL)
    if at < 1:
        return None
    end = at + NOTE_REASSERT_TAIL_LEN
    for k in range(at - 1, max(0, at - NOTE_REASSERT_BACK), -1):
        lda, sta, beq = NOTE_REASSERT_GATE_BEQ
        if data[k] == lda and data[k + 3] == sta and data[k + 6] == beq:
            # BEQ is relative to the byte after its operand.
            target = k + 8 + ((data[k + 7] ^ 0x80) - 0x80)
        elif (data[k] == NOTE_REASSERT_GATE_JMP[0]
              and data[k + 3] == NOTE_REASSERT_GATE_JMP[1]
              and data[k + 4] == NOTE_REASSERT_GATE_JMP[2]
              and data[k + 5] == NOTE_REASSERT_GATE_JMP[3]):
            target = sid.to_offset(data[k + 6] | data[k + 7] << 8)
        else:
            continue
        if target < end:
            # Lands inside the block: it skips part of the oscillator, not the
            # store, so it is not the enable.
            continue
        off = sid.to_offset(data[k + 1] | data[k + 2] << 8) - det.instr_start
        return off if 0 <= off < det.instr_stride else None
    return None


def drum_returns_to_base(sid: SidFile, det: Detection, index: int) -> bool:
    """Does instrument `index`'s bit-$01 drum end back on the note's pitch?

    **Per record, and both halves are needed.** `det.note_reassert_offset` is
    the file-level half (the player has the gated store at all); the record's
    own byte at that offset is the other, and it is the one easy to forget --
    the same trap `det.effect_bit40` has, where a detection flag about a
    player was read as a fact about a record and put 99 noise frames at a
    pitch Thundercats never sounds.

    Deliberately NOT a file-level boolean. Three corpus files (Commando, Geoff
    Capes, Gerry the Germ) carry both a returning record and a parking one,
    and Commando's returning record sounds no note in any of its 19 subtunes
    while the drum a listener validated is a parking one -- so a per-file flag
    would either detune that drum or lose Geoff Capes' and Gerry's.

    **What the corpus census can and cannot check.** It is exact over the 38
    records that carry bit $01 *alone* (bits $02 and $04 clear) and sound a
    note: 328 returns, all under a true gate, and 1635 notes under a false one
    with not a single return. A record that also carries bit $04 is outside
    that population by construction -- its arpeggio moves the pitch down too,
    and no reduction of the trace separates the drum's sweep from it, which is
    why the census excludes them rather than scoring them. The gate is still
    true for those records, because the re-assert is: Commando's record 7
    ($05, gate byte $01) alternates AF58 with the arpeggio note and lands back
    on AF58 on every other frame, which is this store running. What has *not*
    been measured is a bit-$04 record's drum sweep in isolation.
    """
    if not det.effect_drum or det.note_reassert_offset is None:
        return False
    base = det.instr_start + index * det.instr_stride
    if base + det.instr_stride > len(sid.data):
        return False
    if not sid.data[base + 7] & 0x01:
        return False
    return sid.data[base + det.note_reassert_offset] != 0


def _search_all(data: bytes, pattern: str, limit: int = 8):
    """Every offset `pattern` matches, not just the first."""
    out, at = [], 0
    while len(out) < limit:
        i = search_file(data[at:], pattern)
        if i <= -1:
            break
        out.append(at + i)
        at += i + 1
    return out


def _nearest_table(data: bytes, shape: str, pattern_lo: int,
                   sid: SidFile) -> int:
    """The address `shape` names whose table sits nearest the patterns, or -1.

    Only meaningful where the shape matches more than once, which on this
    corpus means a file carrying two copies of one player. See the call site.
    """
    if pattern_lo < 0 or not shape:
        return -1
    hits = _search_all(data, shape)
    if len(hits) < 2:
        return -1
    best, dist = -1, None
    for i in hits:
        addr = _addr16(data, i + 1, i + 2)
        off = sid.to_offset(addr)
        if not 0 <= off < len(data):
            continue
        d = abs(off - pattern_lo)
        if dist is None or d < dist:
            best, dist = addr, d
    return best


def _find_status_bit6(data: bytes) -> bool:
    return _status_bit6_bvs(data) >= 0


# The same test spelled with ZERO-PAGE stores, consulted only where
# STATUS_BIT6_SHAPE matched nothing (a signature encodes an addressing mode).
# Samantha Fox $70AC:
#
#     70AC  B1 EE     LDA ($EE),Y     ; the status byte
#     70AE  95 A9     STA $A9,X
#     70B0  85 B8     STA $B8         ; the scratch copy...
#     70B2  29 1F     AND #$1F
#     70B4  95 A6     STA $A6,X       ; the wait counter
#     70B6  24 B8     BIT $B8         ; ...tested for bit 6 FIRST
#     70B8  70 3C     BVS $70F6       ; past the INY/operand and note reads
#
# and Mega_Apocalypse $4B4A is the same shape. Spellbound $E0C2 stores
# its scratch copy absolute (`8D CD E4`) and computes a volume between the
# counter store and the test (`$E0CE-$E0DA`, no pattern read), so its BIT
# is STATUS_BIT6_LATE_WINDOW bytes on rather than adjacent. Both are required
# to test the very cell the status byte was stored to.
STATUS_BIT6_ZP_SHAPE = "B1 ?? 95 ?? 85 ?? 29 1F 95 ?? 24 ?? 70"
STATUS_BIT6_LATE_SHAPE = "B1 ?? 95 ?? 8D ?? ?? 29 1F 9D ?? ??"
STATUS_BIT6_LATE_WINDOW = 24
# The primary shape with the wait stored TWICE before the test, consulted only
# where every spelling above matched nothing. Kentilla $ABC3:
#
#     ABC3  B1 A9     LDA ($A9),Y     ; the status byte
#     ABC5  9D BC AF  STA $AFBC,X
#     ABC8  8D C9 AF  STA $AFC9       ; the scratch copy...
#     ABCB  29 1F     AND #$1F
#     ABCD  9D FD AF  STA $AFFD,X     ; the note's full length (bit-0 fall)
#     ABD0  9D B9 AF  STA $AFB9,X     ; the wait counter
#     ABD3  2C C9 AF  BIT $AFC9       ; ...tested for bit 6 FIRST
#     ABD6  70 48     BVS $AC20       ; past the operand and note reads
#
# The BVS target is Las Vegas Video Poker's rest (`DEC gatemask` into the
# shared tail that re-writes the record's AD/SR with the gate masked off),
# which `goatwriter.rest_ring` already spells. The BIT must test the cell the
# status byte was stored to. Only Kentilla in the 95-file corpus.
STATUS_BIT6_TWICE_SHAPE = "B1 ?? 9D ?? ?? 8D ?? ?? 29 1F 9D ?? ?? 9D ?? ?? 2C ?? ?? 70"
# The primary shape with code between the counter store and the BIT -- the
# late window above with an ABSOLUTE,X first store where Spellbound's is
# zero-page. Consulted only where every spelling above matched nothing.
# Zoolook $40DA:
#
#     40DA  B1 B2     LDA ($B2),Y     ; the status byte
#     40DC  9D C7 44  STA $44C7,X
#     40DF  8D D6 44  STA $44D6       ; the scratch copy...
#     40E2  29 1F     AND #$1F
#     40E4  9D C4 44  STA $44C4,X     ; the wait counter
#     40E7  A9 4F ... 8D 18 D4        ; the volume ($40E7-$40F5, no pattern read)
#     40F6  2C D6 44  BIT $44D6       ; ...tested for bit 6 FIRST
#     40F9  70 3E     BVS $4139       ; DEC $44D3,X: the gate mask, a rest
#
# Eight more corpus files spell it so (Chain_Reaction, Delta, Devils_Galop,
# Formula_1_Simulator, Master_of_Magic, Proteus, Thing_on_a_Spring, Zoids),
# every one's BVS landing on a DEC of its gate cell. Undetected, each `$4x`
# rest decoded as a hold row and the note before it rang through the rest:
# Zoolook's bass gated 32 frames late after `03 n14 | 4B`.
STATUS_BIT6_LATE_ABS_SHAPE = "B1 ?? 9D ?? ?? 8D ?? ?? 29 1F 9D ?? ??"


def _status_bit6_bvs(data: bytes) -> int:
    """File offset of the bit-6 test's BVS operand, or -1.

    STATUS_BIT6_SHAPE first; the zero-page and late spellings only where it
    matched nothing, so a file the primary shape reads is never disturbed."""
    i = search_file(data, STATUS_BIT6_SHAPE)
    if i >= 1:
        return i + len(STATUS_BIT6_SHAPE.split())
    i = search_file(data, STATUS_BIT6_ZP_SHAPE)
    if i >= 1 and data[i + 5] == data[i + 11]:
        return i + len(STATUS_BIT6_ZP_SHAPE.split())
    i = search_file(data, STATUS_BIT6_LATE_SHAPE)
    if i >= 1:
        return _late_bit6_bvs(data, i, data[i + 5:i + 7],
                              len(STATUS_BIT6_LATE_SHAPE.split()))
    i = search_file(data, STATUS_BIT6_TWICE_SHAPE)
    if i >= 1 and data[i + 6:i + 8] == data[i + 17:i + 19]:
        return i + len(STATUS_BIT6_TWICE_SHAPE.split())
    i = search_file(data, STATUS_BIT6_LATE_ABS_SHAPE)
    if i >= 1:
        return _late_bit6_bvs(data, i, data[i + 6:i + 8],
                              len(STATUS_BIT6_LATE_ABS_SHAPE.split()))
    return -1


def _late_bit6_bvs(data: bytes, i: int, cell: bytes, size: int) -> int:
    """The BVS operand's offset for a late-window spelling matched at `i`:
    the first `BIT cell / BVS` within STATUS_BIT6_LATE_WINDOW bytes of the
    shape's end, or -1 where an operand read comes first."""
    start = i + size
    for k in range(start, min(start + STATUS_BIT6_LATE_WINDOW,
                              len(data) - 4)):
        # INY / LDA (zp),Y: the operand read came first, so whatever
        # bit 6 does later is not the test that skips it.
        if data[k] == 0xC8 and data[k + 1] == 0xB1:
            return -1
        if (data[k] == 0x2C and data[k + 1:k + 3] == cell
                and data[k + 3] == 0x70):
            return k + 4
    return -1


# How far into the bit-6 branch to look for the silencing write. IK+'s is 13
# bytes in, behind a `LDY voice` and a two-cell zeroing; Ricochet's is 6.
REST_SILENCE_WINDOW = 24


def _find_rest_silences(data: bytes) -> bool:
    """Whether a bit-6 rest cuts the voice or merely holds it.

    Our decoder emits a hold row for such an event, which sustains the note
    that was playing. That is right for 40 of the 61 files with the shape --
    Commando's branch target goes straight on to the effect path and touches
    no register. The other 21 silence, in two different ways, and the branch
    target says which:

        914A  DEC .. / LDY voice / LDA #$00 / STA $D406,Y / STA $D405,Y
                                                        (Ricochet, 4 files)
        E138  LDY voice / LDA #$00 / STA .. / STA .. / LDA #$08 / JMP store
                                                        (IK+, 17 files)

    The first zeroes the envelope pair, the second writes the testbit into the
    voice's stored waveform. Both stop the sound; both are a Goattracker
    `KEYOFF`, which is the only row this format has that ends a note without
    starting one.

    **What the probe does not follow** is IK+'s `JMP` -- the `$08` is loaded
    in the rest path and stored one jump away, which was read by hand on that
    file rather than by this function. `#$08` is the testbit constant and it
    appears in no other reachable role here, but the honest statement is that
    this recognises the *load*, not the store.

    **And it is no longer a gate on anything.** v0.5.269 emitted the rest's
    `KEYOFF` only where this returned True, on the reading that the other 40
    players "really do hold". That was a reading of the *branch*: those
    players release the voice across the rest anyway, by the ordinary
    end-of-note path. Measured on the `gate` column over all 40, keying off
    regardless is **26 up, 0 down, 14 unchanged** with `melody` and `retrig`
    unmoved on every one. This stays because the distinction is real and
    worth logging -- one family cuts the sound in the branch, the other a
    frame earlier -- but nothing depends on it.
    """
    return bool(_rest_silence_kind(data))


def _rest_silence_window(data: bytes) -> bytes:
    """The first REST_SILENCE_WINDOW bytes of the bit-6 branch target, or b"".

    Both probes below read the same window, and reading it in one place is
    what keeps them describing the same routine rather than two.
    """
    at = _status_bit6_bvs(data)                 # the BVS's own operand
    if at < 0 or at >= len(data):
        return b""
    rel = data[at] - 256 if data[at] > 127 else data[at]
    target = at + 1 + rel
    if not 0 <= target < len(data):
        return b""
    return data[target:target + REST_SILENCE_WINDOW]


def _rest_silence_kind(data: bytes) -> str:
    """Which *waveform* the silencing branch parks, or "" where none does.

    `"testbit"` writes `#$08` into the voice's stored waveform (IK+, 17
    files); `"envelope"` reaches the same store with the `#$00` still in the
    accumulator and parks that instead (Ricochet, 4 files). Both stop the
    sound and both are a Goattracker KEYOFF, which is why
    `_find_rest_silences` collapses them -- but only the first parks a
    waveform `--rest-wave-silence` can write.

    **The names are older than the reading and they are misleading.** The
    envelope zero is not what separates the two families: it is the half they
    *share*, and all 21 files do it -- see `_find_rest_silence_envelope`. The
    split here is only over the byte left in A at the store.
    """
    window = _rest_silence_window(data)
    if not window:
        return ""
    if b"\xa9\x08" in window:                   # LDA #$08, the testbit
        return "testbit"
    # LDA #$00 into the envelope pair: `STA $D405,Y` / `STA $D406,Y`.
    if (b"\xa9\x00" in window
            and (b"\x99\x05\xd4" in window or b"\x99\x06\xd4" in window)):
        return "envelope"
    return ""


def _find_rest_silence_envelope(data: bytes) -> bool:
    """Whether the bit-6 rest branch zeroes the voice's envelope pair.

    One routine, in 21 corpus files, and the two `_rest_silence_kind`
    families are the same code with a different byte left in A at the end.
    ACE_II `$E157`, whose subsequent `LDA #$08 / JMP` is the only part the
    `"testbit"` name describes:

        E157  DE 53 E9  DEC $E953,X      ; the gate mask, $FF -> $FE
        E15A  AC 4F E5  LDY $E54F        ; the voice's $D400 offset
        E15D  A9 00     LDA #$00
        E15F  99 06 D4  STA $D406,Y      ; SR := 0 -- sustain and RELEASE
        E162  99 05 D4  STA $D405,Y      ; AD := 0
        E165  A9 08     LDA #$08
        E167  4C BD E1  JMP $E1BD        ; -> STA storedwave,X

    Ricochet `$914A` is byte-for-byte the same through the second store and
    then jumps with the `$00` still in A; IK+ `$E135` is the same again with
    the pair written to its *shadow* SID rather than the chip -- `$E5E3` is
    its `$D400` (the per-frame flush at `$E455`/`$E45B`/`$E461` writes
    `$E5E7,Y`/`$E5E4,Y`/`$E5E3,Y` where ACE_II's writes `$D404,Y`/`$D401,Y`/
    `$D400,Y`, and `$EF73 LDA $E5E3,X` reads it back), so its pair is
    `$E5E9`/`$E5E8`. Hence the shape rather than the two literal addresses:
    `LDA #$00` and two indexed stores at consecutive **descending** addresses,
    SR before AD, which is the order all 21 write them in.

    Over the 61 corpus files carrying STATUS_BIT6_SHAPE this matches 21 and
    exactly the 21 `rest_silences` is true of -- no miss and no false
    positive. Pinned by tests/test_rest_envelope.py.

    Why it matters, and why it is not `find_envelope_cut`: that probe finds a
    player which zeroes the pair at **every** note end, so the record's
    release nibble is never heard and `--cut-release` can zero it in the
    instrument. This one zeroes it **only at a rest**. On ACE_II a plain note
    end merely clears the gate ($E1E6 `LDA #$FE / STA $E953,X`, ANDed into
    $D404 at $E464) and the record's release does sound -- so zeroing the
    nibble would be wrong there. The faithful spelling is a `CMD_SETSR $00`
    on the rest row itself, which the next note's instrument load restores
    (gplay.c:398, player.s:882-884). See patterns.decode_entry.
    """
    win = _rest_silence_window(data)
    for k in range(len(win) - 7):
        if (win[k] == 0xA9 and win[k + 1] == 0x00      # LDA #$00
                and win[k + 2] == 0x99 and win[k + 5] == 0x99   # STA abs,Y x2
                and win[k + 7] == win[k + 4]           # same page
                and win[k + 6] == (win[k + 3] - 1) & 0xFF):
            return True
    return False


# IK+ `$E388`, the per-frame block that re-stores a record's waveform when the
# effect byte (+7) has bit $04: `LDA effect / AND #$04 / BEQ / LDA ctr,X / BEQ
# / DEC ctr,X / LDA alt,Y / JMP store / LDA wave,Y`, then `STA stored,X`. Not
# an arpeggio the converter reads -- `effect_arp` is the pitch half -- but the
# waveform half, which writes the stored-waveform cell EVERY frame.
REST_WAVE_REWRITE_SHAPE = ("AD ?? ?? 29 04 F0 ?? BD ?? ?? F0 ?? DE ?? ?? "
                           "B9 ?? ?? 4C ?? ?? B9 ?? ?? 9D ?? ??")
REST_WAVE_REWRITE_BIT = 0x04
REST_WAVE_REWRITE_STORE = 24    # offset of the `9D` in the shape


def rest_wave_rewrite_records(sid: SidFile, det: Detection) -> frozenset:
    """The instrument records whose waveform the player re-stores each frame,
    which undoes the `$08` a bit-6 rest parks there: `rest_wave` skips them.

    The rest branch parks `$08` in the voice's stored-waveform cell and the
    gate stays off; on IK+ that cell is then rewritten by `$E388` on every
    frame a record with effect bit $04 is current, so the park lasts ONE frame
    on such a record and the rest of the rest on every other. MEASURED at
    -t 600 (C:/t/ik-00c9-vibrato-overbend, wruns.py), voice 0:

        record 4 ($0A56, effect $14)  orig  50/0A56 x3  08/0000 x1  50/0000 x96
        record 13 ($00C9, effect $08) orig  10/00C9 x3  08/0000 x387

    A converter that parks `$08` after both held it for 96 frames where the
    original returned to `$50` after one: 4440 voice-0 frames the original
    plays `$50` and ours `$08`, `wave` 0.549 -> 0.465 on the file, though the
    other half of the arm took `bend_ratio` 1.267 -> 0.825.

    Only returned where the block is found AND its store is the cell the rest
    branch's `LDA #$08 / JMP` lands on -- the claim is about this player, not
    about bit $04 in general (Warhawk's `AND #$04` is a pitch arp that writes
    no waveform). Empty for a file without the block. SIXTEEN corpus files
    carry it, not one (scanned at 803b69b: ACE_II, Auf_Wiedersehen_Monty,
    Bangkok_Knights, IK_plus, I_Ball, Kings_of_the_Beach_ingame,
    Nemesis_the_Warlock, Nineteen, Pandora, Powerplay_Hockey, Saboteur_II,
    Shockway_Rider, Star_Paws, Thundercats, Trans-Atlantic, Wiz), so under
    `--rest-wave-silence` the rule reaches all of them; no preset sets that
    option, which is why no preset conversion moves. The set covers every
    record index to 255, past the real table; only a record a voice actually
    names is ever looked up in it.
    """
    data = sid.data
    if det.instr_start < 0 or det.rest_silence_kind != "testbit":
        return frozenset()
    at = search_file(data, REST_WAVE_REWRITE_SHAPE)
    if at < 0:
        return frozenset()
    store = bytes(data[at + REST_WAVE_REWRITE_STORE:
                       at + REST_WAVE_REWRITE_STORE + 3])
    win = _rest_silence_window(data)
    k = win.find(b"\xa9\x08\x4c")                  # LDA #$08 / JMP target
    if k < 0 or k + 5 > len(win):
        return frozenset()
    target = sid.to_offset(win[k + 3] | (win[k + 4] << 8))
    if not 0 <= target < len(data) - 2 or bytes(data[target:target + 3]) != store:
        return frozenset()
    out = set()
    for rec in range(256):
        eff = det.instr_start + rec * det.instr_stride + 7
        if eff >= len(data):
            break
        if data[eff] & REST_WAVE_REWRITE_BIT:
            out.add(rec)
    return frozenset(out)


# --- The instrument effect byte (+7) ---------------------------------------
#
# H2G has always read +7 as a bit-field -- bit $01 a drum, bit $04 an arpeggio
# whose interval is the high nibble -- and written a fabricated wavetable from
# it for every file. That reading is Warhawk's, and it is **not** the format.
# Reading the byte's own consumers out of four other players:
#
#     Warhawk               $15BD   AND #$08 / AND #$01 / AND #$02 / AND #$04
#                                   / LSR x4        <- the bit-field
#     Mega Apocalypse       $4F60   LDA / BEQ       <- whole byte, zero or not
#     W.A.R. Preview        $0CF8   LDA / BEQ, then CLC / ADC
#     One Man and his Droid $1501   LDA / BEQ, then AND #$E0
#     Chicken Song          $15C1   AND #$02, but the block ORAs #$80 into the
#                                   waveform at $D404 -- a noise swap, not a
#                                   pitch rise
#
# So the same bit means different things in different players, and a converter
# that assumes otherwise invents effects. Measured: applying Warhawk's reading
# corpus-wide put 287 frames of pitch movement into W.A.R. Preview and 256 into
# Mega Apocalypse, whose originals have none at all in the traced window.
#
# Hence these two probes, which do not trust the dialect number or a bare
# opcode shape. They resolve the address the instrument-load routine stores +7
# to, and then require the test block to name *that* address. Warhawk $13A2:
#
#     13A2  AD BD 15  LDA effect        13CD  AD BD 15  LDA effect
#     13A5  29 02     AND #$02          13D0  29 04     AND #$04
#     13A7  F0 24     BEQ                13D2  F0 3F     BEQ
#     13A9  AD BF 15  LDA framecount    13D4  AD BD 15  LDA effect
#     13AC  29 03     AND #$03          13D7  4A 4A 4A 4A  LSR x4
#     13AE  D0 1D     BNE                13DB  8D F5 13  STA (into an SBC operand)
#     13B0  FE 7F 15  INC noteindex,X
#
# 4 of 83 convertible corpus files have the rise block, 13 the arpeggio block.
# (Historical. The rise is 5 of 95 since its zero-page spelling, Spellbound,
# was added below -- measured at be0aeb1 + the v0.5.510 merge.)
EFFECT_STORE_ABS = 0x8D
EFFECT_STORE_ZP = 0x85


def _effect_byte_address(sid: SidFile, det: Detection):
    """(address, is_zeropage) the player keeps instrument byte +7 in, or None.

    **No stride condition.** This probed `instr_stride == 8` until v0.5.236,
    which silently switched off *every* effect-byte routine -- the two-stage
    attack, bit $02's alternation, bit $40's pitch, the whole family that reads
    +7 -- for the 9 corpus files whose records are 16 bytes. The address it
    computes is record 0's `+7` and the search is for the player's own
    `LDA base,Y`; neither depends on how far apart the records are, so the
    guard excluded a dialect rather than an error. It was the census's largest
    remaining group: `$04` x11 across five of those nine, whose block is
    `TWO_STAGE_SHAPE` byte for byte.
    """
    if det.instr_start < 0:
        return None
    # Inverse of SidFile.to_offset, and it needs BOTH of that function's
    # branches rather than one.
    #
    # **The comment here used to read "a relocated file would need the
    # relocated form instead, but no such corpus file gets this far". That is
    # FALSE, and I_Ball is the counterexample it was written to excuse.**
    # I_Ball moves $1000 bytes from $9000 to $E000 at init, carries
    # `effect_bit40` TRUE, and reaches this line -- whereupon the naive
    # inversion computes $9712, the address in the file's own image, and
    # searches for `LDA $9712,Y`. The player reads the RELOCATED copy and
    # spells it `LDA $E712,Y`, which is present at offset 600. So the probe
    # returned None on the one file in the corpus that needs it, and every
    # routine gated on the effect byte -- the two-stage attack, bit $02's
    # alternation, bit $40's pitch -- was switched off for it.
    #
    # Ordered the way `to_offset` orders its own branches, and the way
    # `find_relocation` and `find_init_writes` are ordered: the plain form is
    # tried FIRST and the relocation is consulted only where it found nothing,
    # so a file that already reads correctly can never be disturbed by this.
    base = sid.to_address(det.instr_start) + 7
    if not 0 <= base <= 0xFFFF:
        return None
    i = search_file(sid.data, "B9 %02X %02X" % (base & 0xFF, base >> 8))
    if i <= -1:
        r = sid.relocation
        if r is not None and r.src <= base < r.src + r.length:
            moved = base - r.src + r.dst
            if 0 <= moved <= 0xFFFF:
                i = search_file(sid.data,
                                "B9 %02X %02X" % (moved & 0xFF, moved >> 8))
    if i <= -1 or i + 5 >= len(sid.data):
        return None
    store = sid.data[i + 3]
    if store == EFFECT_STORE_ABS:
        return (sid.data[i + 4] | sid.data[i + 5] << 8, False)
    if store == EFFECT_STORE_ZP:
        return (sid.data[i + 4], True)
    return None


# Flash Gordon $128F. The pulse-width sweep, and the only routine in this
# family that writes $D402/$D403 every frame rather than once at note start:
#
#   LDY $1535        ; instrument index * 8, saved by the note-start code
#   LDA bounds,Y     ; one byte holding both turning points
#   AND #$0F         ; low nibble  -> lower bound
#   STA $12D4        ; self-modifies the CMP in the descending branch
#   LDA bounds,Y
#   LSR LSR LSR LSR  ; high nibble -> upper bound
#   STA $12BA        ; self-modifies the CMP in the ascending branch
#
# The two self-modified compares are what make the shape unambiguous: the
# routine writes its own bounds into its own operands, so both nibbles of one
# byte are provably the turning points and nothing else. The block then adds or
# subtracts a rate to a 12-bit per-voice accumulator and flips direction when
# the HIGH nibble reaches a bound -- a triangle wave on the duty cycle, which
# is the sound the aggregate "waveform class agrees" metric cannot see at all.
PULSE_SWEEP = ("AC ?? ?? B9 ?? ?? 29 0F 8D ?? ?? "
               "B9 ?? ?? 4A 4A 4A 4A 8D ?? ??")
# The note-start code that feeds it: instrument index * 8 into Y, then two
# record bytes copied into fixed cells. The second is the sweep rate -- the
# cell the block above reads with `LDA rate / ADC accumulator`.
PULSE_SETUP = "0A 0A 0A A8 8C ?? ?? B9 ?? ?? 8D ?? ?? B9 ?? ?? 8D ?? ??"
# The adding branch sits 26 bytes past the block start in every corpus file
# that carries it; the window is generous enough for a reordered variant and
# short enough not to reach the next routine.
PULSE_SWEEP_WINDOW = 64
# `LDA #$80` -- the noise constant every bit-$01 drum block reaches for, and
# the byte that separates Warhawk's routine from a look-alike that writes a
# per-voice table byte to $D404 instead. Measured, not assumed: 44 of the 45
# corpus files the drum shape matches carry it 40-55 bytes past the match.
DRUM_NOISE_IMMEDIATE = "A9 80"
# Wide enough for all 44 with margin at both ends, narrow enough not to reach
# the routine after the block (the next effect bit's test).
DRUM_NOISE_WINDOW = 64

# The bounds engine's note-start reseed of $D402/$D403 from the instrument
# record's +0/+1 -- see _find_pulse_reseed_gate(). `PULSE_RESEED_ABS` is
# Saboteur_II's own spelling (28 of 42 corpus bounds-engine files): the note
# byte is tested (absolute addressing) immediately before the two stores.
# `PULSE_RESEED_ZP` is the same idiom with the note byte held zero-page
# instead -- a different addressing mode is a different instruction length,
# so it needs its own spelling rather than a near-miss of the first (see
# CLAUDE.md "A signature encodes an addressing mode"). `PULSE_RESEED_UNCOND`
# is the two stores alone, with no BMI/BPL immediately before them -- this is
# what the other 13 files match (e.g. After_8 $11A4, gated instead by a
# `LDA $1684 / BNE` against a cell this signature does not name); matching it
# says only that *something else* gates the reseed, not what.
PULSE_RESEED_ABS = "AD ?? ?? 30 ?? BD ?? ?? 99 02 D4 48 BD ?? ?? 99 03 D4 48"
PULSE_RESEED_ZP = "A5 ?? 30 ?? BD ?? ?? 99 02 D4 48 BD ?? ?? 99 03 D4 48"
PULSE_RESEED_UNCOND = "BD ?? ?? 99 02 D4 48 BD ?? ?? 99 03 D4 48"


def _find_pulse_sweep(sid: SidFile, det: Detection):
    """(bounds_offset, rate_field): the per-frame pulse sweep, or (-1, -1).

    Both halves are required. The sweep block alone gives the bounds array but
    not which record byte sets the rate, and the setup block alone proves
    nothing about what the rate is used for -- it is the `8D` naming the same
    cell the sweep reads that ties them together.

    The bounds array sits outside the instrument records, at a file-dependent
    distance (corpus range: +12 to +348 bytes from `instr_start`), so its
    address is read from the instruction rather than assumed. The rate field is
    +5 in 42 of the 43 corpus files that carry the block; the 43rd resolves
    outside the file and is rejected here rather than trusted.
    """
    i = search_file(sid.data, PULSE_SWEEP)
    j = search_file(sid.data, PULSE_SETUP)
    if i < 1 or j < 1:
        return -1, -1
    found = _pulse_sweep_pair(sid, det, i, j)
    if found == (-1, -1):
        # Fallback, consulted only where the first matches read nothing: a
        # file carrying two copies of the player (Powerplay_Hockey: $37xx
        # with 8-byte records, $45xx with 16) -- every later copy of the
        # block, with the setup in either stride's spelling, taking the one
        # pair that indexes this detection's own records.
        for i2 in _all_matches(sid.data, PULSE_SWEEP):
            for j2 in (_all_matches(sid.data, PULSE_SETUP)
                       + _all_matches(sid.data, PULSE_SETUP_16)):
                if (i2, j2) != (i, j):
                    pair = _pulse_sweep_pair(sid, det, i2, j2)
                    if pair != (-1, -1):
                        return pair
    return found


# The setup block for 16-byte records (`ASL` x4): Powerplay_Hockey $45C9,
# the copy of the player its patterns belong to.
PULSE_SETUP_16 = ("0A 0A 0A 0A A8 8C ?? ?? B9 ?? ?? 8D ?? ?? B9 ?? ?? "
                  "8D ?? ??")


def _all_matches(d: bytes, pattern: str) -> list[int]:
    """Every offset `search_file` would find `pattern` at, in order."""
    out, base = [], 0
    while True:
        k = search_file(d[base:], pattern)
        if k < 1:
            return out
        out.append(base + k)
        base += k


def _pulse_sweep_pair(sid: SidFile, det: Detection, i: int, j: int):
    """`_find_pulse_sweep` for one (sweep block, setup block) pair."""
    # The 16-byte spelling has one more ASL: shift it onto the 8-byte one's
    # offsets.
    j += 1 if sid.data[j + 3] == 0x0A else 0
    bounds_addr = sid.data[i + 4] | sid.data[i + 5] << 8
    rate_addr = sid.data[j + 14] | sid.data[j + 15] << 8
    # The sweep must read the cell the setup writes, or the two blocks belong
    # to different routines and the rate is not this rate.
    if (sid.data[j + 17] | sid.data[j + 18] << 8) != _sweep_rate_cell(sid, i):
        return -1, -1
    try:
        bounds = sid.to_offset(bounds_addr)
        rate_field = sid.to_offset(rate_addr) - det.instr_start
    except Exception:                                    # noqa: BLE001
        return -1, -1
    if not 0 <= bounds < len(sid.data):
        return -1, -1
    if not 0 <= rate_field < det.instr_stride:
        return -1, -1
    return bounds, rate_field


def _find_pulse_reseed_gate(sid: SidFile) -> str:
    """"lda_bmi" / "other" / "": how the note-start code gates the reseed
    of $D402/$D403 -- see the constants above and the Detection field
    docstring. Searched file-wide rather than anchored to the sweep block
    because the note-start routine is a different address range from the
    per-frame sweep; a real false-positive risk is out of scope here since
    the reseed *rule* (bit-7-clear notes reseed, bit-7 notes free-run) has
    only been validated where a caller has confirmed it against a trace
    (Saboteur_II for "lda_bmi", After_8 for "other") -- this function
    reports the spelling, not a guarantee the rule holds for every file
    that matches it.
    """
    if (search_file(sid.data, PULSE_RESEED_ABS) > 0
            or search_file(sid.data, PULSE_RESEED_ZP) > 0):
        return "lda_bmi"
    if search_file(sid.data, PULSE_RESEED_UNCOND) > 0:
        return "other"
    return ""


def _op_length(op: int) -> int:
    """Byte length of a 6502 instruction from its opcode: the aaabbbcc mode
    grid, with the handful of implied/absolute outliers spelled out."""
    if op in (0x00, 0x40, 0x60):                   # BRK, RTI, RTS
        return 1
    if op in (0x20, 0x4C, 0x6C):                   # JSR, JMP abs, JMP ind
        return 3
    cc, bbb = op & 3, (op >> 2) & 7
    if cc == 1:
        return (2, 2, 2, 3, 2, 2, 3, 3)[bbb]
    # cc 0 and 2: immediate/zp, implied or accumulator, absolute, the
    # branch (bbb 4 of cc 0, two bytes), zp,X, implied, abs,X
    return (2, 2, 1, 3, 2, 2, 1, 3)[bbb]


#: How far past the gate the fetch path is followed. The note-start code in
#: every corpus file that carries the gate ends in its `JMP` within 70 bytes
#: (Knucklebusters `$056B` -> `JMP $0851` at `$05C2`, 87 bytes); a path that
#: has not ended by here is not read.
PULSE_FETCH_WINDOW = 0x100


def pulse_fetch_skips_sweep(sid: SidFile) -> bool:
    """Whether the per-record-bounds player's NOTE FETCH never reaches its
    pulse sweep block -- the shape behind the one-frame hold the original's
    sweep takes on every row fetch.

    The reseed gate (`LDA note / BMI skip / ... STA $D402,Y`, the
    `_find_pulse_reseed_gate` "lda_bmi" spelling) sits in the note-start code
    that a voice runs on the frame it fetches, and that code ends in an
    unconditional `JMP` to the voice-loop tail (Knucklebusters `$056B ...
    $05C2 JMP $0851`; Saboteur_II `$F162 ... JMP $F45F`) without ever falling
    into the effects block that holds the sweep (`PULSE_SWEEP`, Knucklebusters
    `$06B5`). A frame that fetches therefore writes no sweep step for that
    voice: the width holds for that frame, whether or not the note reseeds it.

    Read from the bytes: from the gate, follow every fall-through and every
    forward or backward-in-window branch, treat the first `JMP abs` on a path as
    that path's end, and answer True only when every path ends in one and none
    visited the sweep block. A path that returns (`RTS`/`RTI`/`BRK`/`JMP
    (ind)`), leaves `PULSE_FETCH_WINDOW` bytes, or reaches the sweep answers
    False -- a refusal to guess, which keeps the file on today's bytes.
    Checked against a program-counter trace of the original on every
    corpus file this reads True on: the sweep block never ran in a call in
    which the gate ran for the same voice (27 files with the engine
    exercised, 60 s of the start subtune each; tests/test_pulse_hold_on_fetch.py
    re-counts the population).
    """
    d = sid.data
    gate = search_file(d, PULSE_RESEED_ABS)
    if gate < 1:
        gate = search_file(d, PULSE_RESEED_ZP)
    sweep = search_file(d, PULSE_SWEEP)
    if gate < 1 or sweep < 1:
        return False
    seen: set = set()
    jumps = 0
    todo = [gate]
    while todo:
        at = todo.pop()
        while at not in seen:
            if not 0 <= at < len(d) or abs(at - gate) > PULSE_FETCH_WINDOW:
                return False
            seen.add(at)
            if at == sweep:
                return False
            op = d[at]
            if op == 0x4C:                       # JMP abs: this path's end
                jumps += 1
                break
            if op in (0x00, 0x40, 0x60, 0x6C):   # returns / indirect: not read
                return False
            n = _op_length(op)
            if at + n > len(d):
                return False
            if op & 0x1F == 0x10:                # a relative branch
                off = d[at + 1] - 256 if d[at + 1] >= 0x80 else d[at + 1]
                todo.append(at + 2 + off)
            at += n
    return jumps > 0


def _sweep_rate_cell(sid: SidFile, sweep: int) -> int:
    """Address the sweep block loads its per-frame step from.

    Immediately past the bounds read, one branch is `LDA rate / CLC / ADC acc`
    and the other `SEC / LDA acc / SBC rate`. The absolute load in the adding
    branch is the cell. Searched in a window starting at the matched block so
    it stays tied to that routine rather than to any `LDA/CLC/ADC` in the file.
    """
    window = sid.data[sweep:sweep + PULSE_SWEEP_WINDOW]
    i = search_file(window, "AD ?? ?? 18 7D ?? ?? 48")
    if i < 1:
        return -1
    return window[i + 1] | window[i + 2] << 8


def _find_effect_routines(sid: SidFile, det: Detection):
    """(rise, arp, drum, pulse_lo): which +7 bits the player really implements.

    Each probe requires the block to name the *resolved* +7 address, so a
    player that happens to `AND #$04` against something else does not count.
    That distinction is the whole finding: corpus-wide the bits are tested far
    more often than Warhawk's blocks appear -- bit $04 is tested against the
    effect byte in 62 files and only 13 of them arpeggiate with it. See the
    census table in H2G-CONVERSION-METHOD.md section 7.
    """
    found = _effect_byte_address(sid, det)
    if not found:
        return False, False, False, False, 0
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    any_load = "A5 ??" if zp else "AD ?? ??"
    rise = search_file(
        sid.data, f"{load} 29 02 F0 ?? {any_load} 29 03 D0 ?? FE") >= 1
    # A second spelling of the same block, consulted only where the first
    # matched nothing: the note index held zero-page, so the increment is
    # `INC zp,X` (`F6`, two bytes) where Warhawk's is `INC abs,X` (`FE`,
    # three). Spellbound $E2FF, the corpus's only file in this spelling and
    # otherwise Warhawk $13A2 instruction for instruction:
    #
    #     E2FF  A5 BE     LDA $BE        ; effect (+7), zero-page
    #     E301  29 02     AND #$02 / BEQ out
    #     E305  A5 C1     LDA $C1        ; the counter the arpeggio divides too
    #     E307  29 03     AND #$03 / BNE out
    #     E30B  F6 AD     INC $AD,X      ; the voice's note index
    #     E30D  B5 AD     LDA $AD,X / ASL / TAY / LDA $E400,Y ... STA $D400,Y
    #
    # Pinning `FE` read the routine as absent there, so `effect_rise` was
    # False on the one record that sets the bit ($11, effect $56). See
    # tests/test_rise_zp_inc_spelling.py, and the rise branch in
    # goatwriter/wavetable.py for why detecting it moves no emitted byte.
    if not rise:
        rise = search_file(
            sid.data, f"{load} 29 02 F0 ?? {any_load} 29 03 D0 ?? F6") >= 1
    arp = search_file(
        sid.data, f"{load} 29 04 F0 ?? {load} 4A 4A 4A 4A 8D") >= 1
    # A second arpeggio dialect, and the reason 12 corpus files arpeggiate
    # with nothing emitted for them. It takes no interval from the record at
    # all -- the alternate note is a hardcoded `ADC #$0C`, an octave *up*,
    # where the nibble form subtracts. Commando $535E:
    #
    #     535E  AD 23 55  LDA effect
    #           29 04     AND #$04 / BEQ out
    #           AD 25 55  LDA $5525    ; the play routine's own frame counter,
    #           29 01     AND #$01     ; INC'd at its entry point, so this
    #           F0 ??     BEQ even     ; alternates every call
    #           BD FB 54  LDA note,X
    #           18 69 0C  CLC / ADC #$0C
    #
    # Because the interval is in the code and not the record, the high nibble
    # says nothing here -- which is why the nibble rule ("a zero nibble means
    # both halves play the same note") reads these files as having no
    # arpeggio at all. The VB6 original's flat +12 substitution was right for
    # *this* dialect and wrong for the other; h2g had it the other way round.
    #
    # **The counter's mask and the branch's sense vary; the interval does
    # not.** Commando divides the counter with `AND #$01 / BEQ`, but Chimera,
    # Battle of Britain, Game Killer and Master of Magic use `AND #$07 / BEQ`,
    # Rasputin `AND #$02 / BEQ` and Zoids `AND #$04 / BNE` -- six files whose
    # block is otherwise byte-for-byte this one, down to both paths converging
    # on the same `ASL / TAY / LDA freqtable,Y` two instructions later (the
    # `JMP` lands exactly on the `ASL`). Pinning the mask to `01` and the
    # branch to `F0` read the dialect as absent in all six. Both bytes are
    # wildcards here and the branch is tried in both senses, because what the
    # emitter needs is the `ADC` operand -- the interval -- and that is `$0C`,
    # a plain octave, in all seven files. The mask is the *rate*, which
    # `goatwriter._wavetable_entries` does not read: it emits the one-call
    # alternation Commando's `AND #$01` gives. So a widened mask here is a
    # detection fix and not a rate fix; see the note in
    # tests/test_arp_octave.py.
    arp_up = 0
    # The load is two bytes in the zero-page spelling and three in the
    # absolute one, and every offset past it moves with that.
    lead = 2 if zp else 3
    for branch in ("F0", "D0"):
        at = search_file(
            sid.data,
            f"{load} 29 04 F0 ?? AD ?? ?? 29 ?? {branch} ?? BD ?? ?? 18 69 ??")
        if at >= 1 and at + lead + 16 < len(sid.data):
            arp_up = sid.data[at + lead + 16]   # the ADC operand: semitones up
            arp = True
            break
    # Warhawk $1366. Two guard loads follow the bit test -- a per-voice drum
    # counter and the note's own duration -- before the block decrements the
    # counter into $D401 (frequency high) and finally writes #$80 (noise) to
    # $D404. The two BEQ guards are what make this shape specific: a bare
    # `LDA effect / AND #$01 / BEQ` matches far more players than mean by it
    # what Warhawk means.
    #
    # **And the two guards are still not specific enough on their own**: the
    # command-table engine (Chicken Song $133B) wears them exactly -- effect
    # bit test, `LDA $15B5,X / BEQ` on the voice's frequency high byte, `LDA
    # $1590,X / BEQ` on the note's remaining duration -- and then decrements
    # that frequency byte into $D401 and writes $D404 from a *per-voice table*
    # ($15ED,X, or $1596,X on the other branch) rather than from the noise
    # constant. A table byte is whatever the tune put there; #$80 is noise by
    # construction, and it is the noise that makes this routine a drum.
    # So the block must also contain the immediate. Corpus census over the 45
    # files this shape matched: 44 carry `LDA #$80` at 40-55 bytes past the
    # match, and Chicken Song carries none within 256 -- a necessary condition
    # with no false negatives, which is worth more than its raw accuracy
    # implies (§ 7 on discriminators). The store spelling is deliberately not
    # required: 30 of the 44 follow it with `STA $D404,Y` and 14 park it in a
    # per-voice waveform shadow first (Delta $C13B `STA $C2F8,X`), so pinning
    # the store would read the dialect as absent in a third of the family.
    #
    # **And the movement `VIBRATO.md` filed under `drum` for this file is not
    # in the instrument record at all.** Chicken Song's ADSR-$0A00 instrument
    # makes 188 attacks and 1624 ties in 60 s -- a pitch change on *every*
    # frame it sounds, 644 of them reversals -- and that is `$13D8`, a chord
    # arpeggio the **pattern** drives: command $82 stores two signed semitone
    # offsets into `$15DD,X`/`$15E0,X` and sets the per-voice enable `$15E3,X`,
    # command $84 clears it, and a *global* three-phase counter `$15E6`
    # (3 -> 2 -> 1) picks base / +op1 / +op2 each frame. So it is neither the
    # bit-$04 nibble arpeggio ($1392, one alternate note, interval from the
    # record) nor bit $02's noise alternation ($1374) -- and it is per note
    # rather than per instrument: 38 pattern events over 6 distinct offset
    # pairs across records 5, 9 and 10.
    #
    # It was decoded here and not emitted before cmd_chord.py; it is now
    # h2g/cmd_chord.py: the three orderlists walked frame by frame in the
    # player's own order (the counter is global and steps once per ENABLED
    # voice per frame, so a note's rotation is read, not assumed), and each
    # chorded note gets a `CMD_SETWAVEPTR` to a per-chord wavetable block --
    # the interleaved `$83` route -- in Chicken Song and Hollywood or Bust,
    # the only two corpus files with the shape. (Correction to the line
    # above: the enable is NOT per note; `$84` clears it, so a pattern with
    # no chord command plays chorded when the one before it left it set.)
    at = search_file(
        sid.data, f"{load} 29 01 F0 ?? BD ?? ?? F0 ?? BD ?? ?? F0")
    drum = at >= 1 and search_file(
        sid.data[at:at + DRUM_NOISE_WINDOW], DRUM_NOISE_IMMEDIATE) >= 1
    # Warhawk $12A3, Commando $52AC. The other pulse engine: it adds a rate to
    # a running accumulator and writes that to $D402 (pulse LO) alone, never
    # touching $D403, so the width wraps inside one 256-wide band instead of
    # travelling the 12-bit range.
    #
    # `LDY` loads a *byte offset* (instrument index times stride) and
    # `LDA base,Y` reads the instrument records themselves -- Commando's block
    # names $5591, which is where its instrument table starts. See
    # `_find_pulse_lo` for the field layout and the corpus evidence, and
    # PULSE_LO_SHAPES for the zero-page dialect (Samantha Fox, Spellbound).
    pulse_lo = _pulse_lo_block(sid.data, load) is not None
    return rise, arp, drum, pulse_lo, arp_up


# Bit $01's block where the decrement is `DEC freqhi_shadow,X` straight after
# the duration compare, the chip write coming later from that shadow
# (Lightforce `$F3C4`; the same bytes in ten corpus files):
#
#     AD F2 F5  LDA effect / AND #$01 / BEQ out
#     BD E6 F5  LDA freqhi,X / BEQ out
#     BD C2 F5  LDA remaining,X / BEQ out
#     BD C5 F5  LDA dur,X / AND #$1F / SEC / SBC #$01
#     DD C2 F5  CMP remaining,X / BCC noise
#     DE E6 F5  DEC freqhi,X
#
# Siddump of Lightforce's record 2: the register steps `$1168 -> $1068` on the
# note's first sweeping frame, so a sweep of N frames is N decrements on the
# chip, where Warhawk's `LDA freqhi / DEC freqhi / STA $D401` shows N - 1.
DRUM_SHADOW_DEC_SHAPE = ("29 01 F0 ?? BD ?? ?? F0 ?? BD ?? ?? F0 ?? BD ?? ?? "
                         "29 1F 38 E9 01 DD ?? ?? 90 ?? DE ?? ??")


def _find_drum_shadow_dec(sid: SidFile, det: Detection) -> bool:
    """True where `effect_drum`'s block is `DRUM_SHADOW_DEC_SHAPE`, read on
    the resolved effect byte's own load. The zero-page spelling is not
    searched: no corpus file has it, so it reads False."""
    found = _effect_byte_address(sid, det)
    if not found or not det.effect_drum:
        return False
    addr, zp = found
    if zp:
        return False
    load = f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    return search_file(sid.data, f"{load} {DRUM_SHADOW_DEC_SHAPE}") >= 1


# Bit $01 in Tarzan's dialect: a drum whose fall is a 16-bit subtract rather
# than Warhawk's `DEC freqhi`. Tarzan $57EA, the only corpus file in this
# spelling (Flash_Gordon $132C has the same arithmetic but Warhawk's two BEQ
# guards, so `effect_drum` already reads it):
#
#     57EA  AD 06 5A  LDA effect
#           29 01     AND #$01 / BEQ out
#           BD FA 59  LDA freqhi,X / BEQ out   ; the fall stops at hi = 0
#           BD C0 59  LDA ticks,X              ; dead load (no guard)
#           BD C3 59  LDA dur,X / AND #$1F / SEC / SBC #$01
#           DD C0 59  CMP ticks,X / BCC noise  ; tick 0 of the note: no fall
#           BD FD 59  LDA freqlo,X / SBC #$80 / STA freqlo,X
#           B0 03     BCS / DEC freqhi,X       ; 16-bit: $0080 a frame
#           A9 FE     LDA #$FE / STA gatemask,X  ; gate off while it falls
#
# `ticks` is `dur & $1F` at the fetch and decrements once a tick, so the fall
# runs from the first frame of the note's SECOND tick to its end (and from
# frame 1 of a one-tick note, where `dur - 1` borrows to $FF). The play
# routine writes $D404 as `wave & gatemask` and $D400/1 from the shadows
# after every effect block ($58C6), so a later block that rewrites the
# shadows (bit $08's note alternation, bit $40's re-assert) wins.
DRUM_FALL16_SHAPE = ("29 01 F0 ?? BD ?? ?? F0 ?? BD ?? ?? BD ?? ?? 29 1F 38 "
                     "E9 01 DD ?? ?? 90 ?? BD ?? ?? E9 ?? 9D ?? ?? B0 ?? "
                     "DE ?? ?? A9 FE 9D")
# Offset of the `SBC #step` operand into DRUM_FALL16_SHAPE.
DRUM_FALL16_AT_STEP = 29


def _find_drum_fall16(sid: SidFile, det: Detection) -> int:
    """The per-frame step of Tarzan's 16-bit drum fall, or 0."""
    found = _effect_byte_address(sid, det)
    if not found:
        return 0
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    at = search_file(sid.data, f"{load} {DRUM_FALL16_SHAPE}")
    if at < 1:
        return 0
    lead = 2 if zp else 3
    return sid.data[at + lead + DRUM_FALL16_AT_STEP]


# Bit $01 in Chicken Song's dialect: the block `DRUM_NOISE_IMMEDIATE` rejects as
# a drum, read for what it is. Chicken Song $133B:
#
#     133B  LDA effect / AND #$01 / BEQ out
#           LDA freqhi,X / BEQ out         ; the fall stops at hi = 0
#           LDA ticks,X  / BEQ out         ; ticks left in the note
#           LDA len,X / SEC / SBC #$03     ; the note's fetched length - 3
#           CMP ticks,X / LDY voice
#           BCC +                          ; ticks > len - 3: no fall yet
#           LDA freqhi,X / DEC freqhi,X
#           STA $D401,Y                    ; the value BEFORE the DEC
#           LDA wave,X / BNE ++            ; the STORED waveform...
#         + LDA freqhi,X / STA $D401,Y
#           LDA gate,X                     ; ...or the gate-off cell
#        ++ STA $D404,Y
#
# `ticks` is reloaded with `len` at the fetch and decremented once a call, so
# the fall runs from call `SBC operand` of the note (the fetch call is call 0)
# and writes the high byte $0100 lower each call, down to 1 -- and `D404`
# gets the waveform the record stored, not `#$80`. That is why
# `_find_effect_routines` refuses it as a drum: the noise is what makes the
# Warhawk routine a drum, and this one never writes it (44 of the 45 corpus
# files matching the guards carry `LDA #$80` in the block; this is the 45th).
# The two DEC/LDA operands must name the same cell, which is what makes the
# store a falling byte and not any table read.
STORED_WAVE_FALL_SHAPE = ("29 01 F0 ?? BD ?? ?? F0 ?? BD ?? ?? F0 ?? "
                          "BD ?? ?? 38 E9 ?? DD ?? ?? AC ?? ?? 90 ?? "
                          "BD ?? ?? DE ?? ?? 99 01 D4")
# Offsets into STORED_WAVE_FALL_SHAPE (past the effect-byte load): the first
# guard's cell, the SBC operand, the CMP's cell, the LDA and DEC cells.
STORED_WAVE_FALL_AT_HI = 5
STORED_WAVE_FALL_AT_TICKS = 10
STORED_WAVE_FALL_AT_FIRST = 19
STORED_WAVE_FALL_AT_CMP = 21
STORED_WAVE_FALL_AT_LOAD = 29
STORED_WAVE_FALL_AT_DEC = 32


@dataclass(frozen=True)
class StoredWaveFall:
    """Chicken Song's bit-$01 block, read from the block itself."""
    first_call: int     # the note's call (fetch = 0) the fall first writes on


def _find_stored_wave_fall(sid: SidFile, det: Detection) -> Optional[StoredWaveFall]:
    """The block of STORED_WAVE_FALL_SHAPE, or None.

    Keyed on the resolved +7 address like every other effect-byte probe. The
    guards must read the cell the block decrements (`freqhi`), the compare
    must read the cell the second guard read (`ticks`), and a drum -- the
    `#$80` immediate within `DRUM_NOISE_WINDOW` -- is refused, so this can
    never reach a file `effect_drum` reads.
    """
    found = _effect_byte_address(sid, det)
    if not found:
        return None
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    lead = 2 if zp else 3
    data = sid.data
    at = search_file(data, f"{load} {STORED_WAVE_FALL_SHAPE}")
    if at < 1:
        return None
    b = at + lead

    def word(o: int) -> int:
        return data[b + o] | data[b + o + 1] << 8

    if not (word(STORED_WAVE_FALL_AT_HI) == word(STORED_WAVE_FALL_AT_LOAD)
            == word(STORED_WAVE_FALL_AT_DEC)
            and word(STORED_WAVE_FALL_AT_TICKS)
            == word(STORED_WAVE_FALL_AT_CMP)):
        return None
    if search_file(data[at:at + DRUM_NOISE_WINDOW],
                   DRUM_NOISE_IMMEDIATE) >= 1:
        return None
    return StoredWaveFall(first_call=data[b + STORED_WAVE_FALL_AT_FIRST])


# Hubbard's own "skydive" -- bit $02 of the effect byte read as the
# instrument-format article reads it ("a slower frequency down ... AHHHHhhhgh",
# docs/HUBBARD-PLAYER-REFERENCE.md:306), in the dialect that gates it on the
# note's length. Hunter_Patrol $A2C9, byte for byte in ten corpus files:
#
#     A2C9  AD 24 A4  LDA effect
#           29 02     AND #$02 / BEQ out
#           BD FA A3  LDA dur,X      ; the note byte as fetched
#           29 1F     AND #$1F
#           C9 0C     CMP #MIN / BCC out      ; notes shorter than MIN: none
#           BD F7 A3  LDA ticks,X    ; ticks left, DEC'd once a tick
#           C9 09     CMP #LAST / BCS out     ; only in the last LAST ticks
#           AD 26 A4  LDA counter    ; INC'd at the play entry, every call
#           29 01     AND #$01 / BEQ out      ; every other frame
#           BD 1B A4  LDA savehi,X   ; the note's frequency HIGH byte
#           F0 09     BEQ out        ; already at the bottom
#           DE 1B A4  DEC savehi,X
#           AC F0 A3  LDY voiceofs
#           99 01 D4  STA $D401,Y    ; A still holds the value BEFORE the DEC
#
# So the voice's frequency high byte reads savehi, savehi-1, savehi-2 ... on
# alternate frames, over the low byte whatever wrote it last; where the
# record's vibrato rewrites the whole frequency every frame (Hunter_Patrol
# $A1B4), the pitch ALTERNATES between the vibrato and the falling byte.
#
# Warhawk's `29 02 F0 ?? AD ?? ?? 29 03 D0 ?? FE` (the rise) matches nothing
# in any of the ten, which is why `effect_rise` reads False for all of them.
# The two CMP operands vary per file -- (#$0C, #$09) Hunter_Patrol, (#$0C,
# #$08) Gremlins and 5_Title_Tunes, (#$10, #$12) Master_of_Magic, (#$10,
# #$18) Zoids, One_Man_and_his_Droid, Formula_1_Simulator and Proteus,
# (#$1F, #$1E) Last_V8 -- so they are read, never assumed.
SKYDIVE_SHAPE = ("29 02 F0 ?? BD ?? ?? 29 1F C9 ?? 90 ?? BD ?? ?? C9 ?? "
                 "B0 ?? AD ?? ?? 29 01 F0 ?? BD ?? ?? F0 ?? DE ?? ?? "
                 "AC ?? ?? 99 01 D4")
# Offsets into SKYDIVE_SHAPE (past the effect-byte load).
SKYDIVE_AT_MIN = 10
SKYDIVE_AT_LAST = 17
SKYDIVE_AT_COUNTER = 21
SKYDIVE_AT_SAVE = 28
SKYDIVE_AT_DEC = 33


@dataclass(frozen=True)
class Skydive:
    """The skydive block's three operands, read from the block itself."""
    counter: int        # address of the every-other-frame counter
    min_length: int     # a note whose `dur & $1F` is below this has none
    last_ticks: int     # it runs while the ticks-left counter is below this


def _find_skydive(sid: SidFile, det: Detection) -> Optional[Skydive]:
    """The skydive block of SKYDIVE_SHAPE, or None.

    Keyed on the resolved +7 address like every other effect-byte probe, so
    a player that tests bit $02 of something else does not count; and the
    `LDA savehi,X` must name the cell the `DEC` decrements, which is what
    makes the store a falling byte rather than any table read.
    """
    found = _effect_byte_address(sid, det)
    if not found:
        return None
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    lead = 2 if zp else 3
    data = sid.data
    at = search_file(data, f"{load} {SKYDIVE_SHAPE}")
    if at < 1:
        return None
    b = at + lead
    if data[b + SKYDIVE_AT_SAVE:b + SKYDIVE_AT_SAVE + 2] != \
            data[b + SKYDIVE_AT_DEC:b + SKYDIVE_AT_DEC + 2]:
        return None
    return Skydive(
        counter=data[b + SKYDIVE_AT_COUNTER] | data[b + SKYDIVE_AT_COUNTER + 1] << 8,
        min_length=data[b + SKYDIVE_AT_MIN],
        last_ticks=data[b + SKYDIVE_AT_LAST])


# The skydive block WITHOUT its ticks-left window, Game_Killer $0B33 (and,
# with `DE` for `FE`, Battle_of_Britain $82CC and Crazy_Comets $532D):
#
#     0B33  AD 89 0C  LDA effect
#           29 02     AND #$02 / BEQ out
#           BD 5D 0C  LDA dur,X      ; the note byte as fetched ($08D8)
#           29 1F     AND #$1F
#           C9 11     CMP #MIN / BCC out      ; notes shorter than MIN: none
#           AD 8B 0C  LDA counter    ; INC'd at the play entry ($0831),
#           29 01     AND #$01 / BEQ out      ;   behind the outer gate
#           BD 80 0C  LDA savehi,X   ; the note's high byte ($0918, the fetch)
#           F0 09     BEQ out
#           FE 80 0C  INC savehi,X   ; Game_Killer; DEC in the falling files
#           AC 53 0C  LDY voiceofs
#           99 01 D4  STA $D401,Y    ; A holds the value BEFORE the step
#
# No `LDA ticks / CMP #LAST / BCS` between the length test and the counter,
# so the stores run from the note's first effect tick to its last: the high
# byte reads the note's own, one more (one less), two more ... on alternate
# ticks, over whatever low byte was written last. Game_Killer's record 1
# rewrites the whole frequency on the ticks between (its vibrato, $0A1B), so
# siddump of the original, voice 0 from frame 641, reads
# `3426 1A13 3426 35B4 347B 347B 367B 35B4 34ED 3626 3426 37ED 35B4 387B`:
# the record's vibrato (3426/34ED/35B4/367B, steps of $C7) on one tick and
# the rising byte over its low byte on the next, $34 to $44 by the note's
# end, reset by the next fetch.
NOTE_RISE_SHAPE = ("29 02 F0 ?? BD ?? ?? 29 1F C9 ?? 90 ?? AD ?? ?? 29 01 "
                   "F0 ?? BD ?? ?? F0 ?? ?? ?? ?? AC ?? ?? 99 01 D4")
# Offsets into NOTE_RISE_SHAPE (past the effect-byte load).
NOTE_RISE_AT_DUR = 5            # the `LDA dur,X` operand: BD lo hi
NOTE_RISE_AT_MIN = 10
NOTE_RISE_AT_COUNTER = 14
NOTE_RISE_AT_SAVE = 21
NOTE_RISE_AT_STEP = 25          # the opcode: $FE INC, $DE DEC
NOTE_RISE_STEPS = {0xFE: 1, 0xDE: -1}
# The same block stepping TWICE a store, Gerry_the_Germ $E339 (Commando
# $5339 and Geoff_Capes $1339 the same; a byte scan of the 95 files for this
# shape finds those three and no other, the single-step shape the five above):
#
#     E34D  BD 1F E5  LDA savehi,X / BEQ out
#           FE 1F E5  INC savehi,X
#           FE 1F E5  INC savehi,X   ; +2 a store
#           AC EB E4  LDY voiceofs
#           99 01 D4  STA $D401,Y    ; A holds the value BEFORE both steps
#
# siddump of Gerry, voice 1 from its $A0F0 note at frame 3841: `1D46 ...
# 1F46 1D46 2146 1D46 2346 1D46 2546 ...` -- the record's note re-assert
# (+5 nonzero) on the even frames, the byte rising $02 a store on the odd
# ones. A fallback, consulted only where NOTE_RISE_SHAPE matched nothing.
NOTE_RISE_DOUBLE_SHAPE = ("29 02 F0 ?? BD ?? ?? 29 1F C9 ?? 90 ?? AD ?? ?? "
                          "29 01 F0 ?? BD ?? ?? F0 ?? ?? ?? ?? ?? ?? ?? AC "
                          "?? ?? 99 01 D4")


# Monty_on_the_Run $831A: the same block with NO duration test at all -- `AND
# #$02 / BEQ / LDA counter / AND #$01 / BEQ / LDA savehi,X / BEQ / DEC
# savehi,X / LDY / STA $D401,Y` -- so every note of a record setting bit $02
# falls from its first effect tick (`min_length` 0).
NOTE_RISE_NODUR_SHAPE = ("29 02 F0 ?? AD ?? ?? 29 01 F0 ?? BD ?? ?? F0 ?? "
                         "?? ?? ?? AC ?? ?? 99 01 D4")
NODUR_AT_COUNTER = 5
NODUR_AT_SAVE = 12
NODUR_AT_STEP = 16

# Phantoms_of_the_Asteroid $E2FE: the same block spelled through the player's
# store wrappers, and the only corpus file with it (a byte scan of all 95
# files for the shape below, and for a looser one with the step and store
# wildcarded, finds no other):
#
#     E2FE  AD 63 E4  LDA effect         ; the record's +5 copy at $E463
#           29 02     AND #$02 / BEQ out
#           BD 2D E4  LDA dur,X / AND #$1F / CMP #$11 / BCC out
#           BD 2A E4  LDA ticks,X / CMP #$14   ; the flags are never read: the
#                                              ; next LDA overwrites them, so
#                                              ; there is NO ticks-left window
#           AD 65 E4  LDA counter / AND #$01 / BEQ out
#           BD 5A E4  LDA savehi,X / BEQ out
#           FE 5A E4  INC savehi,X
#           AC 23 E4  LDY voiceofs
#           20 46 F0  JSR $F046      ; INC $E6 / STA $D401,Y / DEC $E6
#
# `A` holds the value BEFORE the step, as in NOTE_RISE_SHAPE; only the dead
# compare and the store's spelling differ, which is why that shape missed it.
# siddump of the original, voice 0 from frame 1729 (record 0x0A, the vibrato
# 27A2/27EB/2759/2710 on the even frames): the odd frames read `28EB 29A2
# 2A10 2B59 ...`, the high byte rising $01 a store over the vibrato's low
# byte, and a write log shows the second `D401` store (`hi=27` then `hi=28`)
# on exactly those frames. The JSR's target is read, not assumed: a wrapper
# that does not store to $D401 is not this block.
NOTE_RISE_JSR_SHAPE = ("29 02 F0 ?? BD ?? ?? 29 1F C9 ?? 90 ?? BD ?? ?? C9 ?? "
                       "AD ?? ?? 29 01 F0 ?? BD ?? ?? F0 ?? ?? ?? ?? AC ?? ?? "
                       "20 ?? ??")
JSR_AT_MIN = 10
JSR_AT_COUNTER = 19
JSR_AT_SAVE = 26
JSR_AT_STEP = 30
JSR_AT_STORE = 37
JSR_AT_DUR = 5


def _note_rise_jsr_block(sid: SidFile, data: bytes, load: str) -> int:
    """File offset of NOTE_RISE_JSR_SHAPE's `AND #$02`, or -1.

    Structural beyond the shape: the `JSR` must land on a wrapper whose first
    store (within six bytes) is `STA $D401,Y`, the frequency HIGH byte."""
    at = search_file(data, f"{load} {NOTE_RISE_JSR_SHAPE}")
    if at < 1:
        return -1
    lead = len(load.split())
    b = at + lead
    target = data[b + JSR_AT_STORE] | data[b + JSR_AT_STORE + 1] << 8
    off = sid.to_offset(target)
    if not 0 <= off <= len(data) - 6:
        return -1
    if b"\x99\x01\xd4" not in data[off:off + 6]:
        return -1
    return at


def _note_rise_block(data: bytes, load: str) -> Tuple[int, int]:
    """(file offset of the block's `AND #$02`, its step instructions), or
    (-1, 0): NOTE_RISE_SHAPE, else NOTE_RISE_DOUBLE_SHAPE."""
    for shape, count in ((NOTE_RISE_SHAPE, 1), (NOTE_RISE_DOUBLE_SHAPE, 2)):
        at = search_file(data, f"{load} {shape}")
        if at >= 1:
            return at, count
    return -1, 0


# Bit $02 with NO test but the stepped byte's own: no duration, no ticks left,
# no counter. Thing_on_a_Spring $C2CA. A byte scan of the 95 files also finds
# Devils_Galop, whose init writes `DEC` over the `INC`: it falls there, and is
# not matched (the shape names `INC`, and `sid.data` has the write applied).
#
#     C2CA  AD 9B C4  LDA effect
#           29 02     AND #$02 / BEQ out
#           BD 98 C4  LDA savehi,X / BEQ out   ; the fetch writes it, $C103
#           FE 98 C4  INC savehi,X
#           AC 6C C4  LDY voiceofs
#           99 01 D4  STA $D401,Y    ; A holds the value BEFORE the step
#
# So from the note's second effect frame the high byte reads one more every
# frame, over whatever low byte the record's vibrato left, until the next
# fetch. Thing_on_a_Spring's record 13 (`80 08 41 90 f0 01 e8 02`) on both
# voices that play it: `041B 0439 0548 0648 0739 082A ... 1A1B` over one
# 24-frame note, and the model above matches all 1152 frames of its 44 notes
# in 600 s once a 36-frame note's second fetch (which runs no effects) is
# taken out.
FRAME_RISE_SHAPE = "29 02 F0 ?? BD ?? ?? F0 ?? FE ?? ?? AC ?? ?? 99 01 D4"
FRAME_RISE_AT_SAVE = 5
FRAME_RISE_AT_STEP = 10
# The same block stepping down (`DEC savehi,X`, $DE): Devils_Galop $15B5,
# whose init writes the `DEC` over the `INC` ($18D5 -> $15C1). `LDA savehi,X /
# BEQ` stops it at zero. Its record 10 reads `1A13 1A13 1913 1813 ... 0113`
# and holds `0113`.
FRAME_FALL_SHAPE = "29 02 F0 ?? BD ?? ?? F0 ?? DE ?? ?? AC ?? ?? 99 01 D4"


def _find_frame_rise(sid: SidFile, det: Detection,
                     shape: str = FRAME_RISE_SHAPE) -> bool:
    """Whether the player runs FRAME_RISE_SHAPE (or `shape`, its FALL).

    A fallback: False wherever another reading of bit $02 matched. Keyed on
    the resolved +7 address, and the `INC` must name the cell the `LDA` read.
    """
    if (det.effect_rise or det.effect_fall is not None
            or det.skydive is not None or det.note_rise is not None):
        return False
    found = _effect_byte_address(sid, det)
    if not found:
        return False
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    data = sid.data
    at = search_file(data, f"{load} {shape}")
    if at < 1:
        return False
    b = at + (2 if zp else 3)
    return (data[b + FRAME_RISE_AT_SAVE:b + FRAME_RISE_AT_SAVE + 2]
            == data[b + FRAME_RISE_AT_STEP:b + FRAME_RISE_AT_STEP + 2])


@dataclass(frozen=True)
class NoteRise:
    """The window-less skydive block's operands, read from the block itself."""
    counter: int        # address of the every-other-tick counter
    min_length: int     # a note whose `dur & $1F` is below this has none
    # +1 where the block INCs savehi, -1 where it DECs; +2 / -2 where it
    # steps it twice a store (NOTE_RISE_DOUBLE_SHAPE)
    step: int


@dataclass(frozen=True)
class EffectFall:
    """Bit $02's falling note index, read from the block itself."""
    at: int         # file offset of the block's effect-byte load
    steps: int      # semitones per step: how many `DEC note,X` the block runs
    mask: int       # the counter mask: one step every `mask + 1` counter steps
    counter: int    # the counter's address (zero page when `zp`)
    zp: bool        # the block is spelled in zero page (`DEC zp,X`, `D6`)


# Bit $02 read as the rise's MIRROR. Las_Vegas_Video_Poker $537B, the corpus's
# only file in this dialect (a corpus scan of `{effect} 29 02 F0 ?? {any}
# 29 mm D0 ?? DE` finds no other, tests/test_effect_fall.py):
#
#     537B  AD F7 54  LDA effect
#           29 02     AND #$02 / BEQ out
#           AD F9 54  LDA $54F9      ; the counter the arpeggio divides too
#           29 03     AND #$03 / BNE out
#           DE CC 54  DEC note,X     ; x3: THREE semitones a step
#           DE CC 54
#           DE CC 54
#           BD CC 54  LDA note,X / ASL / TAY / LDA $53F9,Y ... STA $D400/1,Y
#
# Warhawk's rise (`INC` once) matches the same head; the INC/DEC opcode and
# the count of DECs are the only things that tell them apart, so both are
# READ here and the rise's search is not widened. Nothing stops the fall at the
# bottom: the byte runs through zero and on to $FF, and the table lookup
# (`ASL`, so index $80 and up wrap) reads whatever follows the note table.
def _find_effect_fall(sid: SidFile, det: Detection) -> Optional[EffectFall]:
    found = _effect_byte_address(sid, det)
    if not found:
        return None
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    any_load = "A5 ??" if zp else "AD ?? ??"
    width = 2 if zp else 3
    dec = "D6 ??" if zp else "DE ?? ??"
    data = sid.data
    at = search_file(data, f"{load} 29 02 F0 ?? {any_load} 29 ?? D0 ?? {dec}")
    if at < 1:
        return None
    counter_at = at + width + 4 + 1
    mask = data[at + width + 4 + width + 1]
    if mask == 0 or mask & (mask + 1):       # 1, 3, 7 ...: a low-bits mask
        return None
    counter = (data[counter_at] if zp
               else data[counter_at] | data[counter_at + 1] << 8)
    op = at + width + 4 + width + 2 + 2
    opwidth = 2 if zp else 3
    first = data[op:op + opwidth]
    steps = 0
    while (data[op + steps * opwidth:op + (steps + 1) * opwidth] == first
           and steps < 12):
        steps += 1
    return EffectFall(at=at, steps=steps, mask=mask, counter=counter, zp=zp)


def _find_note_rise(sid: SidFile, det: Detection) -> Optional[NoteRise]:
    """The block of NOTE_RISE_SHAPE, or None.

    A fallback: None wherever the rise or the skydive matched, so it cannot
    disturb a file that reads bit $02 already. Keyed on the resolved +7
    address like every other effect-byte probe, and structural beyond the
    shape: the step must be an `INC`/`DEC` of the very cell the `LDA savehi`
    read, which is what makes the store a stepping byte.
    """
    if det.effect_rise or det.skydive is not None:
        return None
    found = _effect_byte_address(sid, det)
    if not found:
        return None
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    lead = 2 if zp else 3
    data = sid.data
    at, count = _note_rise_block(data, load)
    if at < 1:
        # Fallback, consulted only where the dialects above matched nothing.
        nd = search_file(data, f"{load} {NOTE_RISE_NODUR_SHAPE}")
        if nd < 1:
            jr = _note_rise_jsr_block(sid, data, load)
            if jr < 1:
                return None
            b = jr + lead
            step = NOTE_RISE_STEPS.get(data[b + JSR_AT_STEP])
            if (step is None
                    or data[b + JSR_AT_STEP + 1:b + JSR_AT_STEP + 3]
                    != data[b + JSR_AT_SAVE:b + JSR_AT_SAVE + 2]):
                return None
            return NoteRise(
                counter=data[b + JSR_AT_COUNTER]
                | data[b + JSR_AT_COUNTER + 1] << 8,
                min_length=data[b + JSR_AT_MIN], step=step)
        b = nd + lead
        step = NOTE_RISE_STEPS.get(data[b + NODUR_AT_STEP])
        if (step is None or data[b + NODUR_AT_STEP + 1:b + NODUR_AT_STEP + 3]
                != data[b + NODUR_AT_SAVE:b + NODUR_AT_SAVE + 2]):
            return None
        return NoteRise(
            counter=data[b + NODUR_AT_COUNTER]
            | data[b + NODUR_AT_COUNTER + 1] << 8,
            min_length=0, step=step)
    b = at + lead
    step = NOTE_RISE_STEPS.get(data[b + NOTE_RISE_AT_STEP])
    if step is None:
        return None
    # Every step instruction the same `INC`/`DEC` of the cell `LDA savehi`
    # read: the doubled spelling is two of them, never one of each.
    for n in range(count):
        s = b + NOTE_RISE_AT_STEP + 3 * n
        if (data[s] != data[b + NOTE_RISE_AT_STEP]
                or data[s + 1:s + 3]
                != data[b + NOTE_RISE_AT_SAVE:b + NOTE_RISE_AT_SAVE + 2]):
            return None
    return NoteRise(
        counter=data[b + NOTE_RISE_AT_COUNTER]
        | data[b + NOTE_RISE_AT_COUNTER + 1] << 8,
        min_length=data[b + NOTE_RISE_AT_MIN], step=step * count)


# How far into the bit-6 branch to look for a store to the stepped byte.
# Chimera's runs 85 bytes from its target ($C2FF) to the `JMP` that rejoins the
# voice loop; the other four are shorter.
NOTE_RISE_REST_WINDOW = 160


def note_rise_rest_carries_on(sid: SidFile, det: Detection) -> bool:
    """Whether the rise runs on through a bit-6 (no note) event.

    The rise tests the duration byte of whatever event the voice is in
    (`LDA dur,X / AND #$1F / CMP #min`) and steps `savehi`, which the NOTE
    fetch sets to the note's high byte. A status byte with bit 6 branches
    past the note read -- and with it past that store -- so where the status
    byte is stored into the very array the rise reads, and the branch
    target's code writes `savehi` nowhere, the stepping carries on through the
    event, its length counted afresh. Chimera `$C2B0 STA $C634,X` (the status
    byte, before `BIT $C641 / BVS $C2FF`) against `$C511 LDA $C634,X`, and no
    `STA $C656,X` between `$C2FF` and the `JMP $C560` at `$C353`.

    Read from the player's own code; the corpus's five rise players (Chimera,
    Crazy_Comets, Game_Killer, Battle_of_Britain, Human_Race) all show it.
    Only the primary bit-6 spelling is followed (`STATUS_BIT6_SHAPE`), and a
    store to `savehi` anywhere in the window -- aligned or not -- says no.
    """
    nr = det.note_rise
    found = _effect_byte_address(sid, det)
    if nr is None or not found:
        return False
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    data = sid.data
    at, _count = _note_rise_block(data, load)
    if at < 1:
        # The dur-less block (NOTE_RISE_NODUR_SHAPE) reads no duration byte,
        # so there is no array for the status byte to be stored into.
        nd = search_file(data, f"{load} {NOTE_RISE_NODUR_SHAPE}")
        if nd < 1:
            jr = _note_rise_jsr_block(sid, data, load)
            if jr < 1:
                return False
            b = jr + (2 if zp else 3)
            dur = data[b + JSR_AT_DUR:b + JSR_AT_DUR + 2]
            save = data[b + JSR_AT_SAVE:b + JSR_AT_SAVE + 2]
        else:
            b = nd + (2 if zp else 3)
            dur = None
            save = data[b + NODUR_AT_SAVE:b + NODUR_AT_SAVE + 2]
    else:
        b = at + (2 if zp else 3)
        dur = data[b + NOTE_RISE_AT_DUR:b + NOTE_RISE_AT_DUR + 2]
        save = data[b + NOTE_RISE_AT_SAVE:b + NOTE_RISE_AT_SAVE + 2]
    i = search_file(data, STATUS_BIT6_SHAPE)
    if i < 1 or (dur is not None and data[i + 3:i + 5] != dur):
        return False                 # the status byte is not what the rise reads
    bvs = i + len(STATUS_BIT6_SHAPE.split())      # the BVS's own operand
    rel = data[bvs] - 256 if data[bvs] > 127 else data[bvs]
    target = bvs + 1 + rel
    if not 0 <= target < len(data):
        return False
    return b"\x9d" + bytes(save) not in data[target:target + NOTE_RISE_REST_WINDOW]


# Bit $02 read a FIFTH way: the skydive's falling high byte, gated by a count
# of frames since the note began instead of by the note's length. Mega_Apocalypse
# $4DBF, the only corpus file with the block (a byte scan of all 95 files for
# the shape below, and for a looser one with every operand a wildcard, finds
# no other):
#
#     4DBF  A5 EC     LDA $EC         ; the record's effect byte (+7)
#           29 02     AND #$02 / BEQ out
#           A4 E3     LDY $E3         ; record * 8
#           B5 BC     LDA $BC,X       ; frames since the voice's last NON-LEGATO
#                                     ;   note began ($4BDB zeroes it on the
#                                     ;   instrument start, which a note byte's
#                                     ;   bit 7 skips); INC'd at $4E76 every
#                                     ;   frame, a byte, so it WRAPS at 256
#           D9 A7 54  CMP $54A7,Y     ; the record's own threshold
#           90 0C     BCC out
#           29 01     AND #$01 / BEQ out      ; every other frame
#           BD AF 53  LDA $53AF,X     ; savehi: $4BED copies the note's high
#                                     ;   byte here at the instrument start
#           95 C0     STA $C0,X       ; the zero-page frequency HIGH shadow
#           DE AF 53  DEC $53AF,X     ; A holds the value BEFORE the step
#
# Three differences from the skydive (SKYDIVE_SHAPE) and the rise
# (NOTE_RISE_SHAPE), which is why neither matched: the window is a frame count
# per record rather than the note's length or its ticks left; the parity is the
# voice's own counter rather than a global one, so it is a property of the NOTE
# (frame 1, 3, 5 ... from its fetch); and there is no `BEQ` on savehi, so the
# byte runs through zero and on to $FF, $FE ... Hunter_Patrol stops at 1.
# The store goes to the shadow and not to $D401, so it is written by the
# per-frame writer ($4E63) with the low byte the record's vibrato (or nothing)
# left there. Measured on the original (siddump -w, -t 180): voice 1 from
# frame 3745, record 9 (threshold 31, vibrato byte $2D) stores $4E, $4D, $4C ...
# on frames 31, 33, 35 ... of the note and reads its vibrato on the frames
# between, down to $DE at frame 255, where the counter wraps to 0 and the
# stores stop until it is back at 31.
COUNTER_FALL_SHAPE = ("29 02 F0 ?? A4 ?? B5 ?? D9 ?? ?? 90 ?? 29 01 F0 ?? "
                      "BD ?? ?? 95 ?? ?? ?? ??")
# Offsets into COUNTER_FALL_SHAPE (past the effect-byte load).
COUNTER_FALL_AT_COUNTER = 7
COUNTER_FALL_AT_THRESHOLD = 9
COUNTER_FALL_AT_SAVE = 18
COUNTER_FALL_AT_STEP = 22         # the opcode: $DE DEC, $FE INC
COUNTER_FALL_STEPS = {0xDE: -1, 0xFE: 1}


@dataclass(frozen=True)
class CounterFall:
    """The counter-started fall block's operands, read from the block itself."""
    counter: int        # zero-page base of the per-voice frame counter (,X)
    threshold: int      # address of the per-record threshold table (,Y)
    step: int           # -1 where the block DECs savehi, +1 where it INCs


def _find_counter_fall(sid: SidFile, det: Detection) -> Optional[CounterFall]:
    """The block of COUNTER_FALL_SHAPE, or None.

    A fallback: None wherever another reading of bit $02 matched. Keyed on the
    resolved +7 address like every other effect-byte probe, and structural
    beyond the shape: the `DEC`/`INC` must name the very cell the `LDA savehi`
    read, which is what makes the store a stepping byte, and the threshold
    table must lie inside the file for every record.
    """
    if (det.effect_rise or det.skydive is not None
            or det.note_rise is not None):
        return None
    found = _effect_byte_address(sid, det)
    if not found:
        return None
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    lead = 2 if zp else 3
    data = sid.data
    at = search_file(data, f"{load} {COUNTER_FALL_SHAPE}")
    if at < 1:
        return None
    b = at + lead
    step = COUNTER_FALL_STEPS.get(data[b + COUNTER_FALL_AT_STEP])
    if step is None or data[b + COUNTER_FALL_AT_SAVE:
                            b + COUNTER_FALL_AT_SAVE + 2] != \
            data[b + COUNTER_FALL_AT_STEP + 1:b + COUNTER_FALL_AT_STEP + 3]:
        return None
    threshold = (data[b + COUNTER_FALL_AT_THRESHOLD]
                 | data[b + COUNTER_FALL_AT_THRESHOLD + 1] << 8)
    if det.instr_used < 1 or not (
            0 <= sid.to_offset(threshold + (det.instr_used - 1)
                               * det.instr_stride) < len(data)):
        return None
    return CounterFall(counter=data[b + COUNTER_FALL_AT_COUNTER],
                       threshold=threshold, step=step)


# Bit $02 read a FOURTH way -- not the rise, the skydive, the alternation or
# the per-voice two-stage attack. Rasputin $C35A, the only corpus file with
# the block (a byte-level scan for any `AND #$02 / Bxx` followed within 30
# bytes by an `EOR #imm` finds no other file):
#
#     C35A  AD 47 C5  LDA effect
#           29 02     AND #$02 / BEQ out
#           BD 12 C5  LDA ticks,X     ; ticks left; zero in the note's last
#           F0 18     BEQ out         ;   tick, so the block stops there
#           DE 33 C5  DEC count,X     ; per voice, and written NOWHERE else:
#           10 13     BPL out         ;   not at the note, not at init
#           A9 01     LDA #$01        ; reload -> every 2nd effect call
#           9D 33 C5  STA count,X
#           BD 18 C5  LDA wave,X      ; the stored waveform the note wrote
#           49 18     EOR #$18        ; triangle + TEST bit
#           9D 18 C5  STA wave,X      ; kept, so it alternates
#           AC 0B C5  LDY voiceofs
#           99 04 D4  STA $D404,Y     ; gate as stored: ON
#
# It runs after the drum block (`$C31E`, bit $01), so on record 4
# (`80 01 43 07 06 00 00 07`) it overwrites the drum's noise tick: the
# original reads `43 5B 5A 5A` where the drum alone reads `43 80 42 42`.
# Record 10 (`00 04 41 0A 89 00 08 0A`, 416 notes in subtune 0's 180 s)
# alternates `$41`/`$59`.
#
# **The phase is per NOTE, and it is deterministic.** The counter is never
# reset, and a note of L ticks spends `L * c - 1` effect calls on it (the
# fetch call runs no effects, the last tick none either), c = `$C53B + 1` = 2
# calls a tick -- odd, so each bit-$02 event flips the phase. Traced, not
# reasoned: of the consecutive pairs whose phase the trace settles, 130 of
# 130 flip on record 10 and 117 of 117 on record 4, none stay (v0.5.513 +
# the uncommitted c5 merge, -t 180, presets). With c = 2 and the reload 1 the
# toggle period is ONE TICK, so in our calls it is the row's tempo -- 4, 5 or
# 6 across Rasputin's `$FE nn` changes.
#
# **NOT EMITTED AT FIRST, and the reason was measured.** A static emission
# (frame-0 lead, then `wave ^ mask` / `wave` halves of P calls, looping),
# A/B'd under presets at -t 180, P in {4, 5, 6} and both phases: `wave` 0.7675 ->
# 0.7505 / 0.7637 (P=4 A/B), 0.7522 / 0.7563 (P=5), 0.7582 / 0.7576 (P=6) --
# all six LOWER; noise (5454 orig / 5134 ours), nrun, melody and gate
# unmoved on every arm. Even the per-note-correct phase -- each note spliced
# from the P=5 A or B build by its original's phase -- reads 0.7530, below
# the base. Note-aligned (each paired attack compared from its own frame 0,
# drift removed) the same splice lifts record 10's frames 0.535 -> 0.655, so
# the emission is right where it lands; what the lag-aligned column sees is
# Rasputin's clock drift (median attack offset wandering up to +-74 frames;
# one segment was measured as a row of 5.33 calls written as 5), under which
# two alternations at a random offset agree less than an alternation and a
# constant. So no column can adopt this until the drift is repaired, and a
# static phase is wrong for half the notes by construction. Record 4's
# static choice is already what we emit: of its 128 notes 59 toggle on
# frame 1, 5 on frame 2 and 64 never (one-tick notes on the other phase).
#
# **The drift that A/B ran under was not "+-74 frames".** That figure dates
# from before v0.5.510's `_compensate_fractional_rows`. Measured at v0.5.516
# (39b5de2): the matched-attack offset read 8 -> 11 frames against a startup
# lag of 7, so the misalignment was +1 to +4 frames. That tree's Rasputin row
# has the same melody, wave and gate as the A/B's base (0.99939 / 0.7675 /
# 0.5065), but the offsets were not re-taken at 6e467ff itself. The cause
# was `$FE nn` restarting the outer gate as well as reloading it
# (`_find_fe_gate_restart`), which the compensation did not model. With that
# read, the offset is 7 in every 500-frame window (rasputin-clock-drift,
# v0.5.516 + the change).
#
# **EMITTED on that clock** (`goatwriter.wave_eor`, 862f703 / v0.5.522,
# presets, -t 180, --sound): the residue is the voice's event parity
# (`note_parities`, 416 of 416 and 128 of 128 notes' phases predicted against
# the trace), the period the note's mean row tempo, one clone per minority
# residue. `wave` 0.8209 -> 0.8737, `aud` 0.9290 -> 0.9335, `loud` 0.9756 ->
# 0.9786; melody, sequence, adsr and gate unmoved; our noise 4992 -> 4928
# (orig 5454), the 64 record-4 notes whose noise frame the toggle takes.
# docs/H2G-CONVERSION-METHOD.md section 7.aaaaaaaa has the table.
WAVE_EOR_SHAPE = ("29 02 F0 ?? BD ?? ?? F0 ?? DE ?? ?? 10 ?? A9 ?? 9D ?? ?? "
                  "BD ?? ?? 49 ?? 9D ?? ?? AC ?? ?? 99 04 D4")
# Offsets into WAVE_EOR_SHAPE (past the effect-byte load).
WAVE_EOR_AT_TICKS = 5
WAVE_EOR_AT_DEC = 10
WAVE_EOR_AT_RELOAD = 15
WAVE_EOR_AT_STORE = 17
WAVE_EOR_AT_LOAD = 20
WAVE_EOR_AT_MASK = 23
WAVE_EOR_AT_SAVE = 25


@dataclass(frozen=True)
class WaveEor:
    """The EOR block's operands, read from the block itself."""
    counter: int        # the per-voice countdown (base address, indexed by X)
    reload: int         # stored on underflow: the EOR lands every reload+1 calls
    mask: int           # EORed into the stored waveform
    wave: int           # the per-voice stored-waveform cell it reads and keeps
    ticks: int          # the ticks-left cell; zero stops the block


def _find_wave_eor(sid: SidFile, det: Detection) -> Optional[WaveEor]:
    """The EOR block of WAVE_EOR_SHAPE, or None.

    A fallback: None wherever another reading of bit $02 matched, so it can
    never disturb a file that reads the bit already. Keyed on the resolved +7
    address like every other effect-byte probe, and structural beyond the
    shape: the `STA count,X` must name the cell the `DEC` decrements and the
    `STA wave,X` the cell the `LDA` read -- which is what makes it a countdown
    and a kept toggle rather than any two table accesses.
    """
    if (det.effect_rise or det.skydive is not None or det.wave_alternate >= 0
            or det.note_rise is not None or det.counter_fall is not None
            or det.wave_alternate_noise or det.voice_two_stage_alt >= 0):
        return None
    found = _effect_byte_address(sid, det)
    if not found:
        return None
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    lead = 2 if zp else 3
    data = sid.data
    at = search_file(data, f"{load} {WAVE_EOR_SHAPE}")
    if at < 1:
        return None
    b = at + lead

    def word(k: int) -> int:
        return data[b + k] | data[b + k + 1] << 8

    if (word(WAVE_EOR_AT_DEC) != word(WAVE_EOR_AT_STORE)
            or word(WAVE_EOR_AT_LOAD) != word(WAVE_EOR_AT_SAVE)):
        return None
    return WaveEor(counter=word(WAVE_EOR_AT_DEC),
                   reload=data[b + WAVE_EOR_AT_RELOAD],
                   mask=data[b + WAVE_EOR_AT_MASK],
                   wave=word(WAVE_EOR_AT_LOAD),
                   ticks=word(WAVE_EOR_AT_TICKS))


# **The nibble arpeggio's half-period is PER RECORD, chosen by the interval.**
# The block self-modifies the mask its counter is divided by, and picks the
# mask from the nibble it has just stored into the `SBC` operand (Warhawk
# $13DB, International_Karate $B1AA byte for byte):
#
#     13DB  8D F5 13  STA $13F5     ; the nibble -> the SBC operand
#     13DE  A0 02     LDY #$02      ; mask for an interval of an OCTAVE
#     13E0  C9 0C     CMP #$0C
#     13E2  F0 02     BEQ +2
#     13E4  A0 01     LDY #$01      ; mask for every other interval
#     13E6  8C ED 13  STY $13ED     ; -> the AND operand below
#     13E9  AD BF 15  LDA $15BF     ; the play routine's call counter
#     13EC  29 01     AND #$01      ; (self-modified)
#     13EE  D0 09     BNE base      ; zero -> note minus the nibble
#
# `counter & mask` with a power-of-two mask holds each value for `mask`
# counter steps, so an octave record alternates two frames a half and every
# other record one. Read on the original (siddump, 60 s): Warhawk's two
# nibble-$C records ($090E, $080C) run in 2s and 3s, its others in 1s and
# 2s; International_Karate's $0A08 and $0F0B in 2s and 3s and $090A in 1s
# and 2s -- the extra frame being the outer gate's skipped call
# (`goatwriter._gate_calls`), where the counter's `INC` does not run.
#
# Two spellings, both read off the files rather than assumed:
#
# * `NIBBLE_ARP_PERIOD_SHAPE` (above): Warhawk, International_Karate, Thrust,
#   Bump_Set_Spike, Spellbound, Kentilla, Las_Vegas_Video_Poker and
#   Samantha_Fox_Strip_Poker load `#$02` for the octave; Proteus,
#   Chicken_Song and Hollywood_or_Bust `#$04`.
# * `NIBBLE_ARP_PERIOD_OPCODE_SHAPE`: Formula_1_Simulator ($C3B5) also swaps
#   the OPCODE -- `LDA #$69 / CLC` (ADC) for the octave, `LDA #$E9 / SEC`
#   (SBC) otherwise, stored over $C3D6 -- with mask `#$04` for the octave.
#   Its octave records therefore go UP, which `_arp_relative` does not yet
#   read (the period is read here; the sign is a separate defect).
#
# Mozart's block has no such code: its `AND #$01` is constant
# (`NIBBLE_ARP_CONSTANT_MASK_SHAPE`), read since below-99-mozart as `interval`
# -1 and a one-step half for every record. Before that it read as None and
# every record kept a one-frame half, which at -S2 toggled 1.5x too fast
# (tiefr 49% -> 97%, cents 93% -> 99%, v0.5.704; tests/test_mozart_below_99.py).
NIBBLE_ARP_PERIOD_SHAPE = "A0 ?? C9 ?? F0 02 A0 ?? 8C"
# Mozart ($0B0C): `STA nibble / LDA ctr / AND #imm / BNE`, the `AND` constant.
NIBBLE_ARP_CONSTANT_MASK_SHAPE = "AD ?? ?? 29 ?? D0"
NIBBLE_ARP_PERIOD_OPCODE_SHAPE = (
    "C9 ?? F0 08 A0 ?? A9 E9 38 4C ?? ?? A0 ?? A9 69 18 8D")


@dataclass(frozen=True)
class NibbleArpPeriod:
    """The nibble arpeggio's per-record mask choice, and its counter.

    A record whose high nibble is `interval` divides the counter by
    `on_interval`, every other record by `otherwise`; `half(nibble)` is the
    number of counter steps each half of the alternation lasts. `counter` is
    the address the block's `LDA` reads (absolute or zero page), so the
    caller can ask whether its `INC` sits behind an outer gate.
    """
    interval: int
    on_interval: int
    otherwise: int
    counter: int

    def half(self, nibble: int) -> int:
        # `counter & mask` for a one-bit mask holds each value for `mask`
        # steps; `nibble_arp_period` returns None for any other mask.
        return self.on_interval if nibble == self.interval else self.otherwise


def nibble_arp_period(sid: SidFile, det: Detection) -> Optional[NibbleArpPeriod]:
    """The nibble arpeggio's period code, or None where the block has none.

    Re-finds the block `_find_effect_routines` reports as `arp` (the `LSR x4
    / STA` into the `SBC` operand) and reads the code that follows its store.
    None for the fixed-interval dialect and for a player with no nibble
    block. A constant `AND #imm` mask (Mozart) reads as `interval` -1.
    """
    if det.arp_fixed_up:
        return None
    found = _effect_byte_address(sid, det)
    if not found:
        return None
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    at = search_file(sid.data, f"{load} 29 04 F0 ?? {load} 4A 4A 4A 4A 8D")
    if at < 1:
        return None
    lead = 2 if zp else 3
    d = sid.data
    p = at + 2 * lead + 4 + 4 + 3        # past the `STA` into the SBC operand
    if match_at(d, p, NIBBLE_ARP_PERIOD_SHAPE):
        interval, on, other = d[p + 3], d[p + 1], d[p + 7]
        q = p + 11                        # past `STY` into the AND operand
    elif match_at(d, p, NIBBLE_ARP_PERIOD_OPCODE_SHAPE):
        interval, on, other = d[p + 1], d[p + 13], d[p + 5]
        q = p + 17 + 6                    # past both `STA` and `STY`
    elif match_at(d, p, NIBBLE_ARP_CONSTANT_MASK_SHAPE):
        # Mozart ($0B0F): the `AND` carries its mask as an immediate, no
        # per-record choice stored over it. Every record's half is one
        # counter step; `interval` is a value no nibble reaches.
        interval, on, other = -1, d[p + 4], d[p + 4]
        q = p
    else:
        return None
    if any(m == 0 or m & (m - 1) for m in (on, other)):
        return None                       # not a one-bit mask: no plain half
    # The counter load the self-modified `AND` divides: absolute or zp.
    if q + 3 < len(d) and d[q] == 0xAD and d[q + 3] == 0x29:
        counter = d[q + 1] | d[q + 2] << 8
    elif q + 2 < len(d) and d[q] == 0xA5 and d[q + 2] == 0x29:
        counter = d[q + 1]
    else:
        return None
    return NibbleArpPeriod(interval, on, other, counter)


def _find_pulse_lo(sid: SidFile, det: Detection) -> int:
    """File offset of the pulse-lo state array, or -1.

    The block matched by `_find_effect_routines` names the array in its own
    operands:

        LDA base,Y  /  ADC ratecell  /  STA base,Y  /  LDY voice  /  STA $D402,Y

    `base` is the instrument table itself -- the block indexes it by the same
    stride the records use. The field layout is read out of two further sites
    rather than assumed:

    * the rate is not in that block -- `ratecell` is absolute, self-modified at
      note fetch from `base + 6` (Commando $5232). Across the 21 corpus files
      carrying this engine the rate is loaded from **base + 6 in 21 of 21**,
      which is what establishes +6 as the rate field. It agrees with the
      independent SF2 reading recorded in SIDM2-HUBBARD-KNOWLEDGE.md.
    * the width is seeded per note by `PLA / STA base+1,Y / STA $D403,X /
      PLA / STA base,Y / STA $D402,X` (Commando $5326), giving +0 = low and
      +1 = high -- the same two bytes the static path has always written as a
      fixed width. That site is findable in 12 of the 21, and in all 12 the
      high byte is at base+1; the other nine take it by that rule.

    The seeding matters beyond the layout: because the accumulator is reloaded
    at every note fetch, Goattracker's pulse table -- which restarts with the
    note -- models this engine faithfully. A free-running accumulator could not
    have been expressed at all.

    **RETRACTED for the players whose `LDA base,X / STA $D402,Y` is the fetch
    (Master_of_Magic `$C128`): "the accumulator is reloaded at every note
    fetch".** There the fetch reads the record and never stores into it, so
    the accumulator free-runs across notes and a free-running phase CAN be
    expressed (`goatwriter.lo_phase`, option `pulse_lo_phase`): a note opens
    on 16 widths where the seeded program opens on one. The `PLA / STA
    base+1,Y` pair named above is, in Master_of_Magic, the triangle
    engine's store (`$C27F`/`$C286`); that Commando's `$5326` is the same is
    not re-read here.
    """
    found = _effect_byte_address(sid, det)
    if not found:
        return -1
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    block = _pulse_lo_block(sid.data, load)
    if block is None:
        return -1
    lda, rate, spelling = block
    d = sid.data
    base = d[lda + 1] | (d[lda + 2] << 8)
    sta = rate + (3 if d[rate] == 0x6D else 2)
    if spelling >= len(PULSE_LO_SHAPES):
        sta += 2                                   # past the `ORA #imm`
        if d[sta + 6] == 0x20:
            # The JSR spelling: the subroutine must be the one that stores
            # the accumulator to $D402,Y (Phantoms $F04E: `INC $E6 / STA
            # $D402,Y / DEC $E6 / RTS`).
            sub = sid.to_offset(d[sta + 7] | (d[sta + 8] << 8))
            if sub < 0 or d.find(b"\x99\x02\xD4", sub, sub + 6) < 0:
                return -1
    # The store must name the same array the load read, or this is not the
    # accumulate-in-place shape and nothing here is trustworthy.
    if (d[sta + 1] | (d[sta + 2] << 8)) != base:
        return -1
    at = sid.to_offset(base)
    if at < 0 or at + 6 >= len(d):
        return -1
    # The block must be reading the instrument records. Anything else means the
    # signature matched a shape whose field offsets are not the ones above.
    if at != det.instr_start:
        return -1
    # A fallback spelling must also show its rate cell filled from record +6
    # (`LDA instr+6,Y / STA rate`), the field the emitter reads. The absolute
    # spelling takes +6 from its 21-of-21 census above and is not re-checked,
    # so a file that already reads correctly cannot be disturbed by this.
    if spelling:
        six = base + 6
        cell = bytes(d[rate + 1:rate + (3 if d[rate] == 0x6D else 2)])
        store = bytes([0x8D if len(cell) == 2 else 0x85]) + cell
        if d.find(bytes([0xB9, six & 0xFF, six >> 8]) + store) < 0:
            return -1
    return at


# The accumulate block's spellings, tried IN ORDER; the first is the one the
# 21 files above carry, and the others are fallbacks consulted only where it
# matched nothing. Each follows the effect-byte load (`{load}`):
#
#     AND #$08 / BEQ / LDY idx / LDA instr,Y / ADC rate / STA instr,Y /
#     LDY sidoff / STA $D402,Y
#
# The ZERO-PAGE dialect is the triangle's own (PULSE_TRI_ZP_SHAPE): the same
# player family keeps `idx` -- the voice's record offset, filled by `LDA
# instr,X / ASL / ASL / ASL / TAY / STY idx` at note fetch -- in zero page, and
# Samantha Fox keeps the rate there too. Read off the two files that carry it:
#
#     Samantha Fox  7218  A5 E6     LDA eff        Spellbound  E25B  A5 BE
#                   721A  29 08     AND #$08                         29 08
#                   721C  F0 13     BEQ tri ($7231)                  F0 14
#                   721E  A4 EB     LDY idx        (STY $EB, $7173)  A4 BD
#                   7220  B9 07 74  LDA instr,Y                      B9 48 E5
#                   7223  65 BD     ADC rate       (LDA $740D,Y at   6D D0 E4
#                                          $717A; Spellbound $E1BC)
#                   7225  99 07 74  STA instr,Y                      99 48 E5
#                   7228  AC F6 73  LDY sidoff                       AC C3 E4
#                   722B  99 02 D4  STA $D402,Y                      99 02 D4
#
# Same mechanism as Commando's in every respect the emitter reads: the low
# byte accumulates IN the record (+0), +6 is the rate, $D403 is never written
# here, and the BEQ skips to the triangle -- so bit $08 picks this engine over
# that one, exactly as in the absolute dialect. Censused over the corpus (all
# eight LDY/ADC/LDY addressing combinations): the absolute spelling in 21
# files, `A4/6D/AC` in Spellbound only, `A4/65/AC` in Samantha Fox only, and
# no other combination anywhere.
PULSE_LO_SHAPES = (
    "29 08 F0 ?? AC ?? ?? B9 ?? ?? 6D ?? ?? 99 ?? ?? AC ?? ?? 99 02 D4",
    "29 08 F0 ?? A4 ?? B9 ?? ?? 6D ?? ?? 99 ?? ?? AC ?? ?? 99 02 D4",
    "29 08 F0 ?? A4 ?? B9 ?? ?? 65 ?? 99 ?? ?? AC ?? ?? 99 02 D4",
)


# The same block FOLDED: an `ORA #imm` between the ADC and the store, so the
# low byte the record keeps is `(lo + rate) | imm`. Consulted only where every
# PULSE_LO_SHAPES spelling matched nothing, and numbered after them. Ninja
# $CA0F (Chimera, Crazy_Comets, Game_Killer, Human_Race, Last_V8 and its C128
# version are the same bytes but for their operands):
#
#     CA0F  AD 56 CC  LDA effect
#           29 08     AND #$08 / BEQ tri ($CA2D)
#     CA16  AC 48 CC  LDY idx
#     CA19  B9 6F CC  LDA instr,Y      ; the record's running low byte
#     CA1C  6D 3A CC  ADC rate         ; record +6 (no CLC: the carry rides)
#     CA1F  09 40     ORA #$40         ; bit 6 forced on
#     CA21  99 6F CC  STA instr,Y
#     CA24  AC 1E CC  LDY sidoff
#     CA27  99 02 D4  STA $D402,Y      ; $D403 never written here
#
# Phantoms_of_the_Asteroid $E1F6 is the same block storing through a
# subroutine: `JSR $F04E` where $F04E is `INC $E6 / STA $D402,Y / DEC $E6 /
# RTS` -- `_find_pulse_lo` checks the target writes $D402,Y. The `$40` makes
# the low byte skip $00-$3F and $80-$BF: traced on Ninja's record 18 (rate
# $18) the width runs 100, 158, 170, 1C8, 1E0, 1F8, 151 -- the plain spelling
# would read 118, 130, 148 and never carry the fold. Censused over the corpus:
# these 8 files, the operand $40 in all of them, and no file carries both
# this and a PULSE_LO_SHAPES spelling.
PULSE_LO_ORA_SHAPES = (
    "29 08 F0 ?? AC ?? ?? B9 ?? ?? 6D ?? ?? 09 ?? 99 ?? ?? AC ?? ?? 99 02 D4",
    "29 08 F0 ?? AC ?? ?? B9 ?? ?? 6D ?? ?? 09 ?? 99 ?? ?? AC ?? ?? 20 ?? ??",
)


def _pulse_lo_block(d: bytes, load: str):
    """(offset of `LDA instr,Y`, offset of `ADC rate`, spelling index) for the
    first PULSE_LO_SHAPES spelling found after `load`, then the first
    PULSE_LO_ORA_SHAPES one (numbered after them), or None."""
    lead = len(load.split())
    for spelling, shape in enumerate(PULSE_LO_SHAPES + PULSE_LO_ORA_SHAPES):
        off = search_file(d, f"{load} {shape}")
        if off >= 1:
            lda = off + lead + shape.split().index("B9")
            return lda, lda + 3, spelling
    return None


def _pulse_lo_fold_of(sid: SidFile, det: Detection) -> int:
    """`pulse_lo_fold` of the block `_find_pulse_lo` read, or 0."""
    found = _effect_byte_address(sid, det)
    if not found:
        return 0
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    block = _pulse_lo_block(sid.data, load)
    return pulse_lo_fold(sid.data, block[1]) if block else 0


def _pulse_lo_skip_field(sid: SidFile, det: Detection) -> int:
    """The record offset of the byte whose zero value reaches the accumulate
    block with the carry clear, or -1.

    The note-state load of the player this engine lives in (Master_of_Magic
    `$C182`):

        ASL / ASL / ASL / TAY          ; instrument number * 8 -- C = bit 5
        STY idx
        LDA rec+7,Y / STA effect       ; the effect byte the block tests
        LDA rec+6,Y / STA ratecell     ; the rate `ADC` adds
        LDA rec+5,Y / STA vib
        BEQ <LDA effect / AND #$08>    ; no vibrato: straight to the block

    None of those instructions but the shifts touches the carry, so a record
    whose +5 is zero reaches `ADC ratecell` with C = the third shift's carry
    -- 0 for any instrument number under 32 -- and adds EXACTLY its rate each
    tick. A record with a vibrato byte runs the vibrato loop instead, whose
    last `CMP` / `ADC` leaves C = 1 on a note of length >= 4 where the loop
    count is zero: the step is rate or rate + 1 by state this reading does
    not model, so only the zero-byte records are read as exact. The field is
    `rec+5` in every file carrying this dialect (the offset is taken from the
    operands, not assumed).
    """
    d = sid.data
    found = _effect_byte_address(sid, det)
    if not found or found[1] or det.pulse_lo_base < 0:
        return -1
    eff = found[0]
    lo_addr = sid.to_address(det.pulse_lo_base)
    m = re.search(rb"\x0A\x0A\x0A\xA8\x8C..\xB9(..)\x8D(..)\xB9..\x8D..\xB9(..)\x8D..\xF0(.)",
                  d, re.DOTALL)
    if m is None:
        return -1
    # `eff` is the copy the block tests (`STA effect` after `LDA rec+7,Y`).
    if (m.group(1)[0] | m.group(1)[1] << 8) != lo_addr + 7:
        return -1
    tmp = m.group(2)[0] | m.group(2)[1] << 8
    vib = m.group(3)[0] | m.group(3)[1] << 8
    field = vib - lo_addr
    if tmp != eff or not 0 <= field < det.instr_stride:
        return -1
    rel = m.group(4)[0]
    rel -= 0x100 if rel & 0x80 else 0
    target = m.end() + rel
    if not (0 <= target and d[target:target + 5]
            == bytes([0xAD, tmp & 0xFF, tmp >> 8, 0x29, 0x08])):
        return -1
    return field


# The vibrato block the accumulate block follows (Hunter_Patrol `$A154`):
#
#     LDA frame / AND #mask / CMP #half / BCC +2 / EOR #mask / STA cnt
#     ...                                  ; the note's vibrato delta
#     LDA dur,X / AND #$1F / CMP #thr / BCC <store freq>
#     LDY cnt / DEY / BMI <store freq> / CLC / ADC ... / JMP <the DEY>
_VIB_FOLD = re.compile(rb"\xAD(..)\x29(.)\xC9(.)\x90\x02\x49(.)\x8D(..)",
                       re.DOTALL)
_VIB_GATE = re.compile(rb"\xBD(..)\x29\x1F\xC9(.)\x90(.)\xAC(..)\x88\x30(.)\x18",
                       re.DOTALL)
_VIB_STORES = (0x8D, 0x8E, 0x8C, 0x9D, 0x99, 0xCE, 0xDE, 0xFE, 0x6E, 0x4E,
               0x0E, 0x2E, 0x7E, 0x3E, 0x1E, 0x5E)


def _pulse_lo_vib_carry(sid: SidFile, det: Detection, base=None) -> tuple:
    """`Detection.pulse_lo_carry`, or () where the player is not this shape.

    A record whose +5 (vibrato) byte is non-zero runs the vibrato block
    before `ADC rate`, and that block leaves the carry in one of two states
    (`_pulse_lo_skip_field` says why a zero byte is exact):

    * `CMP #thr` of the note byte's duration field sets C = duration >= thr
      and `BCC` skips the loop where it is clear (C = 0 on to `ADC`);
    * with C = 1 the loop's `LDY cnt / DEY / BMI` leaves it set when the
      counter is 0 (no iteration), and a counter >= 1 runs `CLC / ADC / ADC`
      whose last carry is clear (a frequency high byte plus a small delta).

    So `ADC rate` adds `rate + 1` on a frame where the FOLDED frame counter
    is 0 and the voice's note byte `& $1F` reaches the threshold. The frame
    counter must be the player's own call counter: one `INC` and no other
    store, the INC being the first instruction of the play routine.

    `base(address)` reads a counter that is stored to as well: what it holds
    on frame `k`, less `k`, or None (`goatwriter.arpeggio.frame_counter_base`:
    Chimera's `$C661`, cleared by the first call's new-song path at `$C212`).
    """
    d = sid.data
    skip = re.search(rb"\x0A\x0A\x0A\xA8\x8C..\xB9(..)\x8D(..)\xB9..\x8D..\xB9(..)\x8D..\xF0(.)",
                     d, re.DOTALL)
    if skip is None:
        return ()
    lo_end = skip.end()
    window = slice(lo_end, lo_end + 160)
    gate = _VIB_GATE.search(d, window.start, window.stop)
    if gate is None:
        return ()
    fold = None
    for m in _VIB_FOLD.finditer(d, lo_end, lo_end + 160):
        if m.group(5) == gate.group(4) and m.group(2) == m.group(4):
            fold = m
            break
    if fold is None:
        return ()
    # The BCC after the duration test lands on the frequency store.
    rel = gate.group(3)[0]
    target = gate.start(3) + 1 + (rel - 0x100 if rel & 0x80 else rel)
    if not (0 <= target < len(d) and d[target] == 0xAC):
        return ()
    frame = fold.group(1)
    at = sid.to_offset(frame[0] | frame[1] << 8)
    if not 0 <= at < len(d):
        return ()
    image = d[at]
    if d.count(b"\xEE" + frame) != 1 or any(
            d.count(bytes([op]) + frame) for op in _VIB_STORES) or (
            sid.to_address(d.find(b"\xEE" + frame)) != sid.play_addr):
        reads = base(frame[0] | frame[1] << 8) if base is not None else None
        if reads is None:
            return ()
        image = (reads - 1) & 0xFF
    dur = gate.group(1)[0] | gate.group(1)[1] << 8
    durs = [sid.to_offset(dur + x) for x in range(3)]
    if not 0 <= at < len(d) or not all(0 <= o < len(d) for o in durs):
        return ()
    mask = fold.group(2)[0]
    return (image, mask, fold.group(3)[0], gate.group(2)[0],
            tuple(d[o] & 0x1F for o in durs))


def pulse_lo_fold(d: bytes, rate: int) -> int:
    """The `ORA #imm` operand right after the accumulate block's `ADC rate`
    at offset `rate` (PULSE_LO_ORA_SHAPES), or 0 for the plain spellings."""
    adc = 3 if d[rate] == 0x6D else 2
    return d[rate + adc + 1] if d[rate + adc] == 0x09 else 0


# The fourth pulse engine: a per-voice pulse PROGRAM, consulted only where
# none of the bounds, accumulate or triangle engines was read. Star_Paws
# $B27D (Thundercats, Bangkok_Knights and four held DIGI files -- Arcade_
# Classics, BMX_Kidz, Ricochet, Skate_or_Die_intro -- are the same bytes but
# for their operands):
#
#     B27D  AD A1 B6  LDA prog        ; record +6, `LDA $B979,Y / STA` at $B1C5
#           F0 6D     BEQ done        ; program 0: the width holds its seed
#           A8 88     TAY / DEY
#           B9 11 B9  LDA lo,Y / STA $FC
#           B9 13 B9  LDA hi,Y / STA $FD  ; pointer table: lo bytes, then hi
#           DE A4 B8  DEC count,X / BPL add
#           BC A1 B8  LDY pos,X
#     B296  B1 FC     LDA (ptr),Y / BPL entry
#           C9 FE     CMP #$FE / BNE +  ; $FE: count = $FE, skip the add --
#           9D A4 B8  STA count,X       ; read again every frame: a hold
#           4C EF B2  JMP done
#           C9 FF     CMP #$FF / BNE +  ; $FF: back to byte 0, same frame
#           A0 00 F0  LDY #0 / BEQ $B296
#           29 7F 48  AND #$7F / PHA    ; bit 7: the width back to its seed
#           ...       (seed copies -> running width) / PLA
#     B2BC  9D A4 B8  STA count,X       ; frames = byte + 1
#           C8 B1 FC  INY / LDA (ptr),Y / STA delta,X / INY / TYA / STA pos,X
#     B2CA  18 ...    CLC / width += delta, sign-extended, 16 bits
#           99 03 D4  STA $D403,Y / PLA / STA $D402,Y
#
# Every voice resets `pos` and `count` and copies record +0/+1 into the
# running width and the seed at note fetch ($B12E-$B17E), so a program
# restarts with its note -- what a Goattracker pulse table does. Traced on
# Star_Paws' record 0 (program 2, `0C 41 FE`, seed $480): 480 on the fetch
# frame, then 4C1, 502, ... +$41 a frame, the program's first entry read
# the frame after the fetch.
PULSE_PROG_SHAPE = (
    "AD ?? ?? F0 ?? A8 88 B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? DE ?? ?? 10 ?? "
    "BC ?? ?? B1 ?? 10 ?? C9 FE D0 ?? 9D ?? ?? 4C ?? ?? C9 FF D0 ?? A0 00 "
    "F0 ?? 29 7F 48")
# The same engine with its per-voice cells in ZERO PAGE, consulted only where
# PULSE_PROG_SHAPE matched nothing: Mega_Apocalypse $4CD1 spells `DEC count,X`
# `LDY pos,X` and `STA count,X` as D6 / B4 / 95 (the pointer tables, the cell
# fill and the $D403/$D402 store stay absolute, at the same offsets). Every
# operand `_find_pulse_prog` reads sits at the same place in both.
PULSE_PROG_ZP_SHAPE = (
    "AD ?? ?? F0 ?? A8 88 B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? D6 ?? 10 ?? "
    "B4 ?? B1 ?? 10 ?? C9 FE D0 ?? 95 ?? 4C ?? ?? C9 FF D0 ?? A0 00 "
    "F0 ?? 29 7F 48")
PULSE_PROG_STORE = "99 03 D4 68 99 02 D4"


def _find_pulse_prog(sid: SidFile, det: Detection) -> tuple[int, int]:
    """(file offset of the program pointer table's low bytes, program count)
    for PULSE_PROG_SHAPE, or (-1, 0).

    Anchored three ways: the program-number cell must be filled from record
    +6 (`LDA instr+6,Y / STA cell`), the two pointer tables must be adjacent
    (low bytes, then the high bytes `count` later -- their distance is the
    program count: 2 in Star_Paws, Thundercats, Bangkok_Knights, BMX_Kidz
    and Skate_or_Die_intro, 22 in Ricochet, 37 in Arcade_Classics), and the
    block must end in the $D403/$D402 store within 128 bytes."""
    d = sid.data
    off = search_file(d, PULSE_PROG_SHAPE)
    if off < 0:
        off = search_file(d, PULSE_PROG_ZP_SHAPE)
    if off < 0 or det.instr_start < 0:
        return -1, 0
    word = lambda k: d[off + k] | (d[off + k + 1] << 8)
    cell, lo, hi = word(1), word(8), word(13)
    count = hi - lo
    if not 0 < count <= 64:
        return -1, 0
    try:
        six = sid.to_address(det.instr_start) + 6
    except Exception:  # noqa: BLE001
        return -1, 0
    fill = bytes([0xB9, six & 0xFF, six >> 8, 0x8D, cell & 0xFF, cell >> 8])
    if d.find(fill) < 0:
        return -1, 0
    if search_file(d[off:off + 128], PULSE_PROG_STORE) < 0:
        return -1, 0
    at = sid.to_offset(lo)
    if at < 0 or at + 2 * count > len(d):
        return -1, 0
    return at, count


# The triangle sweep, in full, because every field this converter needs is an
# operand of it (Commando $524B, and 23 more files byte-for-byte apart from
# the operands):
#
#     524B  AD 07 55  LDA rate       ; self-modified from record +6 at note fetch
#     524E  F0 62     BEQ done
#     5250  AC 18 55  LDY instidx
#     5253  29 1F     AND #$1F       ; low five bits: frames between steps
#     5255  DE 0D 55  DEC counter,X  ; per VOICE
#     5258  10 58     BPL done
#     525A  9D 0D 55  STA counter,X  ; reload -- so the period is (rate&$1F)+1
#     525D  AD 07 55  LDA rate
#     5260  29 E0     AND #$E0       ; high three bits: the step itself
#     5262  8D 24 55  STA step
#     5265  BD 10 55  LDA dir,X
#     5268  D0 1A     BNE descend
#     526A  AD 24 55  LDA step
#     526D  18        CLC
#     526E  79 91 55  ADC record,Y   ; +0 is the running low byte...
#     5271  48        PHA
#     5272  B9 92 55  LDA record+1,Y ; ...and +1 the running high nibble
#     5275  69 00     ADC #$00
#     5277  29 0F     AND #$0F
#     5279  48        PHA
#     527A  C9 0E     CMP #$0E       ; the upper turnaround, an operand
#     527C  D0 1D     BNE write
#     527E  FE 10 55  INC dir,X
#     ...             descend: the same with SBC, ending CMP #$08
#
# Two things follow that no other engine in this player family does. The width
# is kept *in the instrument record*, so it is shared by every voice sounding
# that instrument and drifts for the rest of the tune; and nothing reseeds it
# at note start, so the sweep free-runs across notes. Goattracker restarts a
# pulse program whenever its instrument is triggered (gplay.c:375-379), so the
# free running is the one part of this that cannot be carried over.
PULSE_TRI_SHAPE = (
    "29 1F DE ?? ?? 10 ?? 9D ?? ?? AD ?? ?? 29 E0 8D ?? ?? "
    "BD ?? ?? D0 ?? AD ?? ?? 18 79 ?? ?? 48 B9 ?? ?? 69 00 29 0F 48 C9 ?? "
    "D0 ?? FE ?? ?? 4C ?? ?? 38 B9 ?? ?? ED ?? ?? 48 B9 ?? ?? E9 00 29 0F "
    "48 C9 ??")
_TRI_BASE = 28      # operand of the ADC record,Y that names the instrument table
_TRI_HI = 40        # operand of CMP #hi
_TRI_LO = 66        # operand of CMP #lo
# The two per-VOICE cells the sweep keeps beside the per-record width: the
# delay counter (`DEC counter,X`) and the direction (`LDA dir,X / BNE
# descend`, INC'd at the top bound and DEC'd at the bottom). Nothing else in
# the player writes either -- censused over the 23 files the walk reaches:
# the sweep's own `STA counter,X` reload and `INC/DEC dir,X` are the only
# stores -- so their image bytes are the state every subtune starts from.
# goatwriter.triangle_start reads them.
_TRI_COUNTER = 3    # operand of DEC counter,X
_TRI_DIR = 19       # operand of LDA dir,X
# The routine is entered eight bytes above the match, at `LDA rate / BEQ /
# LDY idx`; a BEQ landing there is the effect-bit-$08 test that chooses between
# this engine and the accumulate one.
_TRI_ENTRY = 8
# `LDY idx` is the entry's last instruction, so its operand sits two bytes
# above the match: the cell holding the sweeping voice's record offset, which
# the effects path fills from the voice's instrument number (`LDA instr,X /
# ASL / ASL / ASL / TAY / STY idx`).
_TRI_IDX = -2


# TWO SPELLINGS of the same routine, consulted only where PULSE_TRI_SHAPE
# matched nothing (`_tri_variant_match`). Both keep every operand's offset from
# the match except that the second shifts all of those at and after
# `DEC counter,X` by `_TRI_STA_SHIFT`; `pulse_tri_shift` reads which.
#
# * MASKS WILDCARDED. Mozart $0A79 is Commando's routine with the delay mask
#   `AND #$0F` and the step mask `AND #$F0` (a rate of $34 is a step of $30
#   every 5 calls here and of $20 every 21 under Commando's masks). The masks
#   are read off the two operands (`_find_pulse_tri_variant`), never assumed.
# * EXTRA STORE. Commodore_64_Music_Examples $12CC keeps the delay in a
#   scratch cell between the mask and the countdown:
#
#       12C4  AD 27 14  LDA rate / BEQ / LDY $1435
#       12CC  29 1F     AND #$1F
#       12CE  8D 25 14  STA $1425    <- the extra instruction; nothing reads it
#       12D1  DE 2D 14  DEC counter,X
#
#   ($1425 is written once and read by no one -- addr.py over the image.) The
#   rest is Commando's byte for byte. Its width lives in the record and
#   free-runs across notes exactly as Commando's does.
PULSE_TRI_MASKS_SHAPE = (
    "29 ?? DE ?? ?? 10 ?? 9D ?? ?? AD ?? ?? 29 ?? 8D ?? ?? "
    "BD ?? ?? D0 ?? AD ?? ?? 18 79 ?? ?? 48 B9 ?? ?? 69 00 29 0F 48 C9 ?? "
    "D0 ?? FE ?? ?? 4C ?? ?? 38 B9 ?? ?? ED ?? ?? 48 B9 ?? ?? E9 00 29 0F "
    "48 C9 ??")
PULSE_TRI_STA_SHAPE = (
    "29 1F 8D ?? ?? DE ?? ?? 10 ?? 9D ?? ?? AD ?? ?? 29 E0 8D ?? ?? "
    "BD ?? ?? D0 ?? AD ?? ?? 18 79 ?? ?? 48 B9 ?? ?? 69 00 29 0F 48 C9 ?? "
    "D0 ?? FE ?? ?? 4C ?? ?? 38 B9 ?? ?? ED ?? ?? 48 B9 ?? ?? E9 00 29 0F "
    "48 C9 ??")
_TRI_STA_SHIFT = 3
_TRI_STEP_MASK = 14     # operand of the second AND, before the shift


def _tri_variant_match(d: bytes) -> int:
    """File offset of the first fallback spelling of the triangle, or -1."""
    off = search_file(d, PULSE_TRI_MASKS_SHAPE)
    return off if off >= 0 else search_file(d, PULSE_TRI_STA_SHAPE)


def pulse_tri_shift(sid: SidFile, off: int) -> int:
    """How far `_TRI_COUNTER`, `_TRI_DIR`, `_TRI_BASE`, `_TRI_HI` and
    `_TRI_LO` move for the match at `off`: `_TRI_STA_SHIFT` where the byte
    after the delay mask is the extra `STA` ($8D) and not `DEC` ($DE)."""
    return _TRI_STA_SHIFT if sid.data[off + 2] == 0x8D else 0


def pulse_tri_offset(sid: SidFile, det: Detection) -> int:
    """File offset of the triangle match that indexes `det`'s own instrument
    table, or -1 -- `_find_pulse_tri`'s anchor, for the readers that need the
    routine's other operands. PULSE_TRI_SHAPE first; its two fallback
    spellings (`_tri_variant_match`) only where it matched nothing. Add
    `pulse_tri_shift` to every operand offset but `_TRI_IDX`."""
    off = search_file(sid.data, PULSE_TRI_SHAPE)
    if off < 0:
        off = _tri_variant_match(sid.data)
    if off < 0:
        return -1
    d = sid.data
    base_at = off + _TRI_BASE + pulse_tri_shift(sid, off)
    base = d[base_at] | (d[base_at + 1] << 8)
    return off if sid.to_offset(base) == det.instr_start else -1


def _find_pulse_tri(sid: SidFile, det: Detection) -> tuple[int, int, bool]:
    """(low nibble, high nibble, gated on bit $08) for the triangle, or -1s.

    Both bounds come out of the routine's own CMP operands. They are $08 and
    $0E in all 24 corpus files that carry this engine, which is exactly why
    they are read rather than written down here -- a constant that holds
    everywhere is indistinguishable from one nobody checked.

    Anchored the way `_find_pulse_lo` is: the block must be indexing the
    instrument table this detection already found. A signature this long
    matching something else is unlikely, but "unlikely" is not the standard the
    rest of this file holds itself to, and the operand is right there.
    """
    off = search_file(sid.data, PULSE_TRI_SHAPE)
    if off < 0:
        return -1, -1, False
    d = sid.data
    base = d[off + _TRI_BASE] | (d[off + _TRI_BASE + 1] << 8)
    if sid.to_offset(base) != det.instr_start:
        return -1, -1, False
    lo, hi = d[off + _TRI_LO] & 0x0F, d[off + _TRI_HI] & 0x0F
    if hi <= lo:
        return -1, -1, False
    entry = off - _TRI_ENTRY
    return lo, hi, _tri_gated(d, entry, off)


def _tri_gated(d: bytes, entry: int, below: int) -> bool:
    """Whether an `AND #$08 / BEQ` within 64 bytes above `below` lands on
    `entry` -- the effect-bit-$08 test choosing the triangle over the
    accumulate engine. Shared by both dialects of the triangle."""
    return any(d[k] == 0x29 and d[k + 1] == 0x08 and d[k + 2] == 0xF0
               and k + 4 + d[k + 3] == entry
               for k in range(max(0, below - 64), entry))


def _find_pulse_tri_variant(sid: SidFile, det: Detection):
    """(lo, hi, gated, step_mask, delay_mask) for the two fallback spellings
    of the free-running triangle (PULSE_TRI_MASKS_SHAPE, PULSE_TRI_STA_SHAPE),
    or None. Only where PULSE_TRI_SHAPE matched nothing.

    The same anchor `_find_pulse_tri` has (the `ADC record,Y` operand names
    this detection's instrument table), plus the two it lacks because the
    masks are no longer fixed by the signature: the rate cell the routine
    loads must be filled from record +6 (`LDA instr+6,Y / STA rate`), and
    the masks must be disjoint with a non-zero step."""
    d = sid.data
    if search_file(d, PULSE_TRI_SHAPE) >= 0:
        return None
    off = _tri_variant_match(d)
    if off < 0 or det.instr_start < 0:
        return None
    sh = pulse_tri_shift(sid, off)
    base = d[off + _TRI_BASE + sh] | (d[off + _TRI_BASE + sh + 1] << 8)
    if sid.to_offset(base) != det.instr_start:
        return None
    delay_mask, step_mask = d[off + 1], d[off + _TRI_STEP_MASK + sh]
    if not step_mask or step_mask & delay_mask:
        return None
    entry = off - _TRI_ENTRY
    if entry < 0 or d[entry] != 0xAD:
        return None
    rate_cell = bytes(d[entry + 1:entry + 3])
    six = sid.to_address(det.instr_start) + 6
    if d.find(bytes([0xB9, six & 0xFF, six >> 8, 0x8D]) + rate_cell) < 0:
        return None
    lo = d[off + _TRI_LO + sh] & 0x0F
    hi = d[off + _TRI_HI + sh] & 0x0F
    if hi <= lo:
        return None
    return lo, hi, _tri_gated(d, entry, off), step_mask, delay_mask


# The same triangle in a SECOND DIALECT, consulted only where PULSE_TRI_SHAPE
# matched nothing. Samantha Fox $7238 (Spellbound $E27D is the same bytes but
# for its operands and an absolute rate cell):
#
#     7231  A5 BD     LDA rate       ; record +6, copied at $717A (LDA $740D,Y)
#     7233  F0 4A     BEQ done
#     7235  AC F6 73  LDY sidoff     ; the voice's $D400 offset
#     7238  29 0F     AND #$0F       ; LOW FOUR bits: frames between steps
#     723A  D6 C3     DEC counter,X
#     723C  10 41     BPL done
#     723E  95 C3     STA counter,X
#     7240  A5 BD     LDA rate
#     7242  29 F0     AND #$F0       ; HIGH FOUR bits: the step   <- match
#     7244  85 E7     STA step
#     7246  B5 C6     LDA dir,X
#     7248  D0 16     BNE descend
#     724A  A5 E7     LDA step
#     724C  18        CLC
#     724D  75 DC     ADC acc_lo,X   ; a per-VOICE zero-page accumulator...
#     724F  48        PHA
#     7250  B5 E0     LDA acc_hi,X
#     7252  69 00     ADC #$00
#     7254  29 0F     AND #$0F
#     7256  48        PHA
#     7257  C9 0E     CMP #$0E       ; upper turnaround
#     ...             descend: SBC step, ending CMP #$08
#
# Two differences from the absolute dialect, and both matter to the emitter:
#
# * **The masks are $F0 / $0F, not $E0 / $1F.** A rate of $24 is a step of
#   $20 every five frames here and of $20 every five there, but a rate of $34
#   is $30 every five here and $20 every 21 there. Read off the two AND
#   operands, never assumed from the dialect.
# * **The accumulator is per voice and RESEEDED at every note fetch**:
#   `LDA instr+0,X / STA $D402,Y / PHA / LDA instr+1,X / STA $D403,Y / PHA
#   ... PLA / STA acc_hi,X / PLA / STA acc_lo,X` (Samantha Fox $7110-$7136).
#   That is what anchors the match on the instrument table, since the ADC
#   operand here is the accumulator rather than the record; and it means the
#   sweep restarts with the note exactly as a Goattracker pulse program
#   does, so this dialect has none of the absolute one's free-running loss.
PULSE_TRI_ZP_SHAPE = (
    "29 ?? 85 ?? B5 ?? D0 ?? A5 ?? 18 75 ?? 48 B5 ?? 69 00 29 0F 48 C9 ?? "
    "D0 ?? F6 ?? 4C ?? ?? 38 B5 ?? E5 ?? 48 B5 ?? E9 00 29 0F 48 C9 ??")
_TRIZ_STEP_MASK = 1     # operand of AND #step_mask
_TRIZ_HI = 22           # operand of CMP #hi
_TRIZ_LO = 44           # operand of CMP #lo
# The head above the match: `AND #delay_mask / DEC counter,X / BPL / STA
# counter,X`, then the rate reload (2 or 3 bytes) the match follows.
PULSE_TRI_ZP_HEAD = "29 ?? D6 ?? 10 ?? 95 ??"
PULSE_TRI_ZP_SEED = "BD ?? ?? 99 02 D4 48 BD ?? ?? 99 03 D4 48"


def _rate_loads(d: bytes, at: int) -> list:
    """Each `LDA rate` that could end just before `at` -- absolute, zero-page,
    or both where the bytes allow either reading; the caller's checks pick."""
    out = []
    if at >= 3 and d[at - 3] == 0xAD:
        out.append(bytes(d[at - 3:at]))
    if at >= 2 and d[at - 2] == 0xA5:
        out.append(bytes(d[at - 2:at]))
    return out


def _find_pulse_tri_zp(sid: SidFile, det: Detection):
    """(lo, hi, gated, step_mask, delay_mask) for the zero-page dialect of the
    triangle (PULSE_TRI_ZP_SHAPE), or None.

    Every field is read and every one is cross-checked, because this match's
    own operands do not name the instrument table:

    * the step cell, direction flag and accumulator pair must be the same
      cells in the ascent and the descent;
    * the rate must be loaded identically at the routine's entry and at the
      reload, and that rate cell must be filled from record +6 (`LDA
      instr+6,Y / STA rate`);
    * the accumulator pair must be seeded from record +0/+1 by the note
      fetch (PULSE_TRI_ZP_SEED, then `PLA / STA acc_hi,X / PLA / STA
      acc_lo,X` within 64 bytes);
    * the two masks must be disjoint and the step mask non-zero.
    """
    d = sid.data
    off = search_file(d, PULSE_TRI_ZP_SHAPE)
    if off < 0:
        return None
    step_cell, dir_cell = d[off + 3], d[off + 5]
    acc_lo, acc_hi = d[off + 12], d[off + 15]
    if not (d[off + 9] == d[off + 34] == step_cell and d[off + 26] == dir_cell
            and d[off + 32] == acc_lo and d[off + 37] == acc_hi):
        return None
    for load in _rate_loads(d, off):
        head = off - len(load) - 8
        entry = head - len(load) - 5
        if (entry >= 0 and match_at(d, head, PULSE_TRI_ZP_HEAD)
                and d[head + 3] == d[head + 7]
                and bytes(d[entry:entry + len(load)]) == load
                and match_at(d, entry + len(load), "F0 ?? AC ?? ??")):
            break
    else:
        return None
    step_mask, delay_mask = d[off + _TRIZ_STEP_MASK], d[head + 1]
    if not step_mask or step_mask & delay_mask:
        return None
    # The rate cell is record +6.
    rate_at = sid.to_address(det.instr_start + 6)
    fill = bytes([0xB9, rate_at & 0xFF, rate_at >> 8]) + (
        bytes([0x85]) if len(load) == 2 else bytes([0x8D])) + load[1:]
    if d.find(fill) < 0:
        return None
    # The accumulator is seeded from record +0/+1 at the note fetch.
    base = sid.to_address(det.instr_start)
    pulls = bytes([0x68, 0x95, acc_hi, 0x68, 0x95, acc_lo])
    seeded = False
    at = d.find(pulls)
    while at >= 0 and not seeded:
        for k in range(max(0, at - 64), at):
            if (match_at(d, k, PULSE_TRI_ZP_SEED)
                    and (d[k + 1] | (d[k + 2] << 8)) == base
                    and (d[k + 8] | (d[k + 9] << 8)) == base + 1):
                seeded = True
                break
        at = d.find(pulls, at + 1)
    if not seeded:
        return None
    lo, hi = d[off + _TRIZ_LO] & 0x0F, d[off + _TRIZ_HI] & 0x0F
    if hi <= lo:
        return None
    return lo, hi, _tri_gated(d, entry, head), step_mask, delay_mask


# The per-voice triangle in a THIRD spelling, consulted only where both
# PULSE_TRI_SHAPE and PULSE_TRI_ZP_SHAPE matched nothing: the zero-page
# dialect's routine instruction for instruction, every cell ABSOLUTE.
# Bump_Set_Spike $B2A4 (eight corpus files carry it, read at v0.5.583:
# Bump_Set_Spike, Formula_1_Simulator, International_Karate, Kentilla,
# Las_Vegas_Video_Poker, Proteus, Thrust, Warhawk):
#
#     B2A4  AD DE B4  LDA rate       ; record +6, copied at $B1C6 (LDA $B519,Y)
#     B2A7  F0 59     BEQ done
#     B2A9  AC C2 B4  LDY sidoff
#     B2AC  29 0F     AND #$0F       ; delay mask
#     B2AE  DE E6 B4  DEC counter,X
#     B2B1  10 4F     BPL done
#     B2B3  9D E6 B4  STA counter,X
#     B2B6  AD DE B4  LDA rate
#     B2B9  29 F0     AND #$F0       ; step mask   <- match
#     B2BB  8D 05 B5  STA step
#     B2BE  BD E9 B4  LDA dir,X
#     B2C1  D0 1A     BNE descend
#     B2C3  AD 05 B5  LDA step / CLC / ADC acc_lo,X ($B50D) / PHA
#     B2CB  BD 10 B5  LDA acc_hi,X / ADC #0 / AND #$0F / PHA / CMP #$0E
#     ...             descend: SBC step, ending CMP #$08
#
# and the note fetch reseeds the pair exactly as Samantha Fox's does,
# PULSE_TRI_ZP_SEED then `PLA / STA acc_hi,X / PLA / STA acc_lo,X` with
# absolute stores (`$B14A`-`$B174`, direction and counter zeroed at `$B167`).
# A rest falls into the same tail (`$B0E1 BVS $B12B` -> `$B12E`), as in
# rest_reseed's two files. Before this the record's sweep fell through to
# the static width: the bass (record 2, rate $40) sat on $080 for the whole
# tune where the player climbs $080, $0C0, $100, ... every call. Kentilla
# carries the same routine at $AD96 (cells $AFF7,X / $AFFA,X, seeded at
# $AC3F-$AC64), its record 7 frozen at $080 where the player sweeps
# $080 -> $1E0 per note.
PULSE_TRI_ABSX_SHAPE = (
    "29 ?? 8D ?? ?? BD ?? ?? D0 ?? AD ?? ?? 18 7D ?? ?? 48 BD ?? ?? 69 00 "
    "29 0F 48 C9 ?? D0 ?? FE ?? ?? 4C ?? ?? 38 BD ?? ?? ED ?? ?? 48 BD ?? ?? "
    "E9 00 29 0F 48 C9 ??")
_TRIA_HI = 27
_TRIA_LO = 53
PULSE_TRI_ABSX_HEAD = "29 ?? DE ?? ?? 10 ?? 9D ?? ??"


def _find_pulse_tri_absx(sid: SidFile, det: Detection):
    """`_find_pulse_tri_zp` for PULSE_TRI_ABSX_SHAPE: the same fields, read
    and cross-checked the same way, with two-byte operands."""
    d = sid.data
    off = search_file(d, PULSE_TRI_ABSX_SHAPE)
    if off < 0:
        return None

    def w(k: int) -> int:
        return d[k] | (d[k + 1] << 8)

    step_cell, dir_cell = w(off + 3), w(off + 6)
    acc_lo, acc_hi = w(off + 15), w(off + 19)
    if not (w(off + 11) == w(off + 41) == step_cell
            and w(off + 31) == dir_cell
            and w(off + 38) == acc_lo and w(off + 45) == acc_hi):
        return None
    for load in _rate_loads(d, off):
        head = off - len(load) - 10
        entry = head - len(load) - 5
        if (entry >= 0 and match_at(d, head, PULSE_TRI_ABSX_HEAD)
                and w(head + 3) == w(head + 8)
                and bytes(d[entry:entry + len(load)]) == load
                and match_at(d, entry + len(load), "F0 ?? AC ?? ??")):
            break
    else:
        return None
    step_mask, delay_mask = d[off + 1], d[head + 1]
    if not step_mask or step_mask & delay_mask:
        return None
    rate_at = sid.to_address(det.instr_start + 6)
    fill = bytes([0xB9, rate_at & 0xFF, rate_at >> 8]) + (
        bytes([0x85]) if len(load) == 2 else bytes([0x8D])) + load[1:]
    if d.find(fill) < 0:
        return None
    if not _seeded_from_record(sid, det, acc_lo, acc_hi):
        return None
    lo, hi = d[off + _TRIA_LO] & 0x0F, d[off + _TRIA_HI] & 0x0F
    if hi <= lo:
        return None
    return lo, hi, _tri_gated(d, entry, head), step_mask, delay_mask


def _seeded_from_record(sid: SidFile, det: Detection, acc_lo: int,
                        acc_hi: int) -> bool:
    """Whether a note fetch seeds the absolute per-voice pair from record
    +0/+1: PULSE_TRI_ZP_SEED, then `PLA / STA acc_hi,X / PLA / STA
    acc_lo,X` within 64 bytes."""
    d = sid.data
    base = sid.to_address(det.instr_start)
    pulls = bytes([0x68, 0x9D, acc_hi & 0xFF, acc_hi >> 8,
                   0x68, 0x9D, acc_lo & 0xFF, acc_lo >> 8])
    at = d.find(pulls)
    while at >= 0:
        for k in range(max(0, at - 64), at):
            if (match_at(d, k, PULSE_TRI_ZP_SEED)
                    and (d[k + 1] | d[k + 2] << 8) == base
                    and (d[k + 8] | d[k + 9] << 8) == base + 1):
                return True
        at = d.find(pulls, at + 1)
    return False


# The per-voice triangle in the COMMAND-TABLE engine (Hollywood_or_Bust
# $06AB, Chicken_Song $1291), consulted only where every spelling above
# matched nothing. PULSE_TRI_ABSX_SHAPE's routine with three differences:
#
#     06AB  AD 87 09  LDA rate       ; record +6 ($05C8 LDA $0A01,Y)
#     06AE  F0 59     BEQ done       ; no LDY sidoff here
#     06B0  29 0F     AND #$0F / DEC ctr,X / BPL / STA ctr,X
#     06BA  AD 87 09  LDA rate
#     06BD  29 F0     AND #$F0       <- match
#     06BF  4A        LSR            ; THE STEP IS HALVED: rate $80 steps $40
#     06C0  8D A1 09  STA step
#     ...             ascent as ABSX, ending CMP $09AB,X  -- the bounds are
#     ...             descent as ABSX, ending CMP $09AE,X -- per-VOICE CELLS
#
# The cells are written only by pattern command handler `$0880 STA $09AB,X /
# STA $09AE,X`; nothing else stores them, so where no pattern uses that
# command the image bytes are the bounds for the whole tune. This reading
# takes them only where all three voices' cells agree; a pattern that uses
# the command is not checked here (Hollywood_or_Bust's $83 is used by none
# of its 49 patterns, read at v0.5.583). Chicken_Song therefore declines:
# its voice 3 cells hold $01/$04 against $08/$0F, and one program per
# record cannot turn at both. The seed is ABSX's at the shared
# fetch tail ($054F-$056D, skipped on a tie by `AND #$20 / BNE`).
PULSE_TRI_CMD_SHAPE = (
    "29 ?? 4A 8D ?? ?? BD ?? ?? D0 ?? AD ?? ?? 18 7D ?? ?? 48 BD ?? ?? "
    "69 00 29 0F 48 DD ?? ?? D0 ?? FE ?? ?? 4C ?? ?? 38 BD ?? ?? ED ?? ?? "
    "48 BD ?? ?? E9 00 29 0F 48 DD ?? ??")


def _read_pulse_tri_cmd(sid: SidFile, det: Detection):
    """(gated, step_mask, delay_mask, lo_cell, hi_cell, dir_cell,
    counter_cell) for PULSE_TRI_CMD_SHAPE, or None: every cross-check
    `_find_pulse_tri_absx` makes, and not yet the bounds."""
    d = sid.data
    off = search_file(d, PULSE_TRI_CMD_SHAPE)
    if off < 0:
        return None

    def w(k: int) -> int:
        return d[k] | (d[k + 1] << 8)

    step_cell, dir_cell = w(off + 4), w(off + 7)
    acc_lo, acc_hi = w(off + 16), w(off + 20)
    hi_cell, lo_cell = w(off + 28), w(off + 55)
    if not (w(off + 12) == w(off + 43) == step_cell
            and w(off + 33) == dir_cell
            and w(off + 40) == acc_lo and w(off + 47) == acc_hi):
        return None
    # The entry is `LDA rate / BEQ`, with `LDY sidoff` after it in
    # Chicken_Song ($1286) and without in Hollywood_or_Bust ($06AB).
    for load, after in ((ld, af) for ld in _rate_loads(d, off)
                        for af in ("F0 ??", "F0 ?? AC ?? ??")):
        head = off - len(load) - 10
        entry = head - len(load) - len(after.split())
        if (entry >= 0 and match_at(d, head, PULSE_TRI_ABSX_HEAD)
                and w(head + 3) == w(head + 8)
                and bytes(d[entry:entry + len(load)]) == load
                and match_at(d, entry + len(load), after)):
            break
    else:
        return None
    step_mask, delay_mask = d[off + 1], d[head + 1]
    if not step_mask or step_mask & delay_mask:
        return None
    rate_at = sid.to_address(det.instr_start + 6)
    fill = bytes([0xB9, rate_at & 0xFF, rate_at >> 8]) + (
        bytes([0x85]) if len(load) == 2 else bytes([0x8D])) + load[1:]
    if d.find(fill) < 0:
        return None
    if not _seeded_from_record(sid, det, acc_lo, acc_hi):
        return None
    return (_tri_gated(d, entry, head), step_mask, delay_mask,
            lo_cell, hi_cell, dir_cell, w(head + 3))


def _pulse_tri_cmd_cells(sid: SidFile, lo_cell: int, hi_cell: int):
    """[(lo, hi)] for voices 0..2 read off the two bound cells' image bytes,
    or None where a cell is out of the file or a voice's high does not exceed
    its low."""
    d = sid.data
    out = []
    cells = []
    for cell in (lo_cell, hi_cell):
        at = sid.to_offset(cell)
        if at < 0 or at + 3 > len(d):
            return None
        cells.append([b & 0x0F for b in d[at:at + 3]])
    for lo, hi in zip(*cells):
        if hi <= lo:
            return None
        out.append((lo, hi))
    return out


#: How far past the counter's zeroing the fetch path is followed for the
#: sweep (Chicken_Song `$1155` -> `$1298`, 323 bytes; Hollywood_or_Bust
#: `$0565` -> `$06B2`, 333).
PULSE_TRI_FIRST_STEP_WINDOW = 0x200


def _pulse_tri_cmd_first_step(sid: SidFile, det: Detection) -> bool:
    """Whether the command-table triangle's note fetch STEPS the sweep in the
    call that fetches, so a note's first width is the seed plus one step.

    Read from the bytes. The fetch tail zeroes the direction and the delay
    counter (`LDA #$00 / STA dir,X / STA counter,X`, Chicken_Song `$1150`)
    and the sweep opens `DEC counter,X / BPL done`: a zero counter goes
    negative on its first decrement, so the first call that RUNS the sweep
    steps. Whether that is the fetching call depends on the fetch path
    falling into the sweep rather than jumping past it to the voice-loop
    tail -- Bump_Set_Spike's per-voice triangle does the second -- so this
    follows the path: every fall-through, both arms of every branch, a
    forward `JMP abs` (a backward one is the loop to the voice tail and ends
    the path), a `JSR` stepped over, and answers True only when it reaches
    that `DEC counter,X`.

    Measured on the originals' traces (first 70 s, every gate-rising frame
    whose width is a record seed or a seed plus a step): Chicken_Song 138
    attacks on seed+step only and none on seed only, Hollywood_or_Bust
    365 / 139; the eight per-voice files whose fetch jumps past the sweep
    open on the seed alone (Bump_Set_Spike 732 / 0, Las_Vegas_Video_Poker
    696 / 0, Warhawk 598 / 0, Proteus 718 / 0, Spellbound 487 / 0,
    Formula_1_Simulator 336 / 0, Kentilla 193 / 0, Thrust 193 / 0).
    """
    read = _read_pulse_tri_cmd(sid, det)
    if read is None:
        return False
    return pulse_tri_fetch_reaches_sweep(sid, read[5], read[6])


def pulse_tri_fetch_reaches_sweep(sid: SidFile, dir_cell: int,
                                  ctr_cell: int) -> bool:
    """The walk `_pulse_tri_cmd_first_step` describes, for a per-voice
    triangle whose direction and delay-counter cells are given: whether the
    note fetch that zeroes them (`LDA #$00 / STA dir,X / STA counter,X`)
    reaches the sweep's `DEC counter,X`."""
    d = sid.data
    zero = bytes([0xA9, 0x00, 0x9D, dir_cell & 0xFF, dir_cell >> 8,
                  0x9D, ctr_cell & 0xFF, ctr_cell >> 8])
    dec = bytes([0xDE, ctr_cell & 0xFF, ctr_cell >> 8])
    sweep = d.find(dec)
    start = d.find(zero)
    if sweep < 0 or start < 0 or d.find(dec, sweep + 1) >= 0:
        return False
    start += len(zero)
    seen: set = set()
    todo = [start]
    while todo:
        at = todo.pop()
        while at not in seen:
            if not 0 <= at < len(d) or abs(at - start) > PULSE_TRI_FIRST_STEP_WINDOW:
                break
            seen.add(at)
            if at == sweep:
                return True
            op = d[at]
            if op in (0x00, 0x40, 0x60, 0x6C):   # returns / indirect: path ends
                break
            n = _op_length(op)
            if at + n > len(d):
                break
            if op == 0x4C:                       # JMP abs: forward only
                target = sid.to_offset(d[at + 1] | d[at + 2] << 8)
                if target > at:
                    todo.append(target)
                break
            if op & 0x1F == 0x10:                # a relative branch: both arms
                off = d[at + 1] - 256 if d[at + 1] >= 0x80 else d[at + 1]
                todo.append(at + 2 + off)
            at += n
    return False


def _find_pulse_tri_cmd(sid: SidFile, det: Detection):
    """(lo, hi, gated, step_mask, delay_mask) for PULSE_TRI_CMD_SHAPE, or
    None. Cross-checked as `_find_pulse_tri_absx` is, and declined where the
    three voices' bound cells disagree (`_find_pulse_tri_cmd_voices`)."""
    read = _read_pulse_tri_cmd(sid, det)
    if read is None:
        return None
    gated, step_mask, delay_mask, lo_cell, hi_cell = read[:5]
    bounds = _pulse_tri_cmd_cells(sid, lo_cell, hi_cell)
    if bounds is None or len(set(bounds)) != 1:
        return None
    lo, hi = bounds[0]
    return lo, hi, gated, step_mask, delay_mask


def _find_pulse_tri_cmd_voices(sid: SidFile, det: Detection):
    """((lo, hi, gated, step_mask, delay_mask), per-voice bounds) for
    PULSE_TRI_CMD_SHAPE where the voices' bound cells DISAGREE, or None.

    Chicken_Song: hi cells $15CB = 0F 0F 04, lo cells $15CE = 08 08 01, so
    voices 1 and 2 turn between nibbles 8 and F and voice 3 between 1 and 4.
    Nothing writes the cells (the command handler $1460 that does ran 0
    times in 9000 frames), so the image bytes hold for the whole tune. The
    pair most voices share is the global one -- the lowest voice winning a
    tie -- and `goatwriter.pulse.tri_record_bounds` overrides it for the
    records a different voice sounds, because a Goattracker pulse program is
    one per RECORD and the player's turn is one per VOICE."""
    read = _read_pulse_tri_cmd(sid, det)
    if read is None:
        return None
    gated, step_mask, delay_mask, lo_cell, hi_cell = read[:5]
    bounds = _pulse_tri_cmd_cells(sid, lo_cell, hi_cell)
    if bounds is None or len(set(bounds)) == 1:
        return None
    lo, hi = max(bounds, key=lambda b: (bounds.count(b), -bounds.index(b)))
    return (lo, hi, gated, step_mask, delay_mask), tuple(bounds)


# A per-instrument BYTE-CODE WAVE PROGRAM, and the most widespread instrument
# mechanism this project has found unread: **29 of the 95 corpus files**. It was
# known in two of them (ACE II and Auf Wiedersehen Monty, as `effect_bit80
# == "program"`); the other 27 include the file whose snare a listener reported
# missing.
#
# The interpreter, Trans-Atlantic $0B4E (the operands differ; the shape does
# not):
#
#     0B4E  B9 6B 11  LDA ptrs,Y      ; Y = i * stride -- 16-bit per instrument
#     0B51  85 F0     STA $F0
#     0B53  B9 6C 11  LDA ptrs+1,Y
#     0B56  85 F1     STA $F1
#     0B58  BD 4D 10  LDA pc,X        ; per-VOICE program counter
#     0B5B  A8        TAY
#     0B5C  B1 F0     LDA ($F0),Y     ; fetch an opcode
#     0B5E  10 1E     BPL threebyte   ; < $80
#     0B60  C9 85     CMP #$85
#     0B62  D0 03     BNE twobyte
#     0B64  4C 60 0C  JMP done        ; $85 -- HOLD, the counter does not move
#
# Three opcodes, and nothing else:
#
#     $85          hold here for the rest of the note (the program's end)
#     >= $80       2 bytes: waveform -> $D404, then frequency HIGH -> $D401.
#                  Both written *directly*, bypassing the normal path, so the
#                  pitch is absolute and has nothing to do with the note.
#     < $80        3 bytes: waveform, then a 16-bit value SUBTRACTED from the
#                  voice's frequency accumulator (`SEC / LDA lo,X / SBC (ptr),Y
#                  / STA lo,X` then the high byte with the borrow). A downward
#                  pitch slide, per step.
#
# Trans-Atlantic's GT 3 -- the snare -- is `81 30 | 10 00 02 | 40 C0 03 |
# 80 30 | 80 15 | 80 20 | ...`: noise at $30xx, then two slides down under a
# released triangle and pulse, then three more noise pitches. Its first two
# bytes are literally "noise at $30xx", which is the 43 onsets the trace shows
# on voice 2 and which no conversion has ever emitted.
#
# The gating bit is the test *immediately* above the pointer load, and reading
# it needs that anchor. A first attempt scanned 40 bytes back from the fetch for
# any `AND #$xx / BEQ` and returned $01 for 21 of the 29 files, which looked
# like the drum bit in the other dialect and was dismissed as a wrong match. It
# was not wrong -- it was under-anchored, and $01 really is the gate in 13 of
# them. In *these* players effect bit $01 selects a wave program, where in
# Warhawk's dialect it means a drum; no file does both, so nothing `--effects`
# reads collides with it.
#
#     0B44  AD FB 0E  LDA effect      ; Trans-Atlantic: bit $08
#     0B47  29 08     AND #$08
#     0B49  F0 51     BEQ skip
#     0B4B  8E A2 0D  STX save
#     0B4E  B9 6B 11  LDA ptrs,Y      ; <- the anchor
#
#     E3D2  AD 7B E5  LDA effect      ; ACE II: bit $80, tested by sign
#     E3D5  10 51     BPL skip
#
# Read across the corpus: $01 in 13 files, $80 in 2 (ACE II and Monty, via
# `BPL`), $08 in 2, $20 in 1, and one shape (Mega Apocalypse) this walk does not
# recognise. Where detection independently knows the effect-byte cell -- 18 of
# the 29 -- the operand the branch tests is that same cell, which is what makes
# this the instrument's own flag rather than some other state.
WAVE_PROGRAM_FETCH = "B1 ?? 10 ?? C9 85 D0 03"
WAVE_PROGRAM_HOLD = 0x85
# The same interpreter in the `$1003` interleaved dialect (Go_Go_Dash,
# Lakers_vs_Celtics, Lion_Heart, Pacific_Coast, Radio_ACE, Sun_Never_Shines --
# exactly the six files that carry it, census at v0.5.566) tests `$86` BEFORE
# the `$85` hold, so `WAVE_PROGRAM_FETCH` never matches:
#
#     1699  B1 F8     LDA ($F8),Y
#     169B  10 40     BPL slide
#     169D  C9 86     CMP #$86        ; <- the extra opcode
#     169F  D0 19     BNE $16BA
#     16A1  C8 / B1 F8 / AA           ; X = operand n
#     16A5  A0 00 / CA / 30 0A        ; Y = start of entry n ...
#     16AA  B1 F8 / 30 01 / C8 / C8 / C8 / 4C A7 16
#     16B4  AE 9C 1A / 4C 99 16       ; ... and fetch again, in the SAME frame
#     16BA  C9 85 / D0 03 / 4C B7 17  ; the `$85` hold, as before
#
# `$86 n` is a JUMP to the n-th opcode of the program (3 bytes for a `< $80`
# slide, 2 for a `>= $80` set), which is what makes these programs LOOP: the
# `$04D5` / `$04F9` records of Pacific_Coast end `80 15 80 20 80 10 86 04`, a
# noise pitch walking `$15 $20 $10` for as long as the note is held -- the
# 3285 and 2210 reversals `vib_census` found with none in ours. A rescue:
# consulted only where `WAVE_PROGRAM_FETCH` found nothing.
WAVE_PROGRAM_FETCH_LOOP = "B1 ?? 10 ?? C9 86 D0 ??"
WAVE_PROGRAM_JUMP = 0x86
_WAVE_PROGRAM_SIGN_BRANCH = (0x10, 0x30)     # BPL / BMI -- the bit is $80
_WAVE_PROGRAM_BRANCH = (0x10, 0x30, 0xD0, 0xF0)


def _wave_program_fetch_site(sid: SidFile, det: Optional[Detection]) -> int:
    """File offset of the `WAVE_PROGRAM_FETCH` this detection's player runs.

    **A file carrying two copies of the player carries two fetches, and the
    first in the file is not the selected engine's.** Powerplay Hockey's
    cue engine fetches at `$3975` from the array at `$3C00` (the `$3BA0`
    table's, one row past its 12 records); its tune engine -- the one
    `presets.json` selects and the one whose patterns convert -- fetches at
    `$471D` from `$4A08`, inside its own 16-byte records. A file-wide
    `search_file` returned `$3975` for both, so `wave_program_entries` on
    the tune engine's records would have dereferenced the cue engine's
    pointers with the tune engine's record offsets. `_find_fixed_pitch_index`
    already reads its array off the selected engine; this is the same
    scoping for the same cell's other meaning.

    The anchor is the effect cell `_effect_byte_address` names for the
    instrument table the detection settled on: the gate `find_wave_program`
    walks back to is `LDA effect / AND #bit / branch`, so the selected
    engine's block names that cell within the same 40-byte window the walk
    already searches. Corpus census at v0.5.486: 29 files carry the fetch;
    27 carry it once, One_on_One four times with the first anchored, and
    Powerplay twice with the second -- so this moves Powerplay and nothing
    else. Where nothing anchors (no detection, no instrument table, or a
    dialect that loads the cell some other way) the first site is returned,
    which is the file-wide reading this replaces: a rescue may save a file
    that reads nothing and must never disturb one that reads correctly.
    """
    d = sid.data
    sites = _search_all(d, WAVE_PROGRAM_FETCH)
    if not sites:
        # The `$86` jump dialect: the hold test follows within a few bytes.
        sites = [k for k in _search_all(d, WAVE_PROGRAM_FETCH_LOOP)
                 if bytes((0xC9, WAVE_PROGRAM_HOLD, 0xD0, 0x03)) in d[k + 8:k + 56]]
    if not sites:
        return -1
    if len(sites) == 1 or det is None:
        return sites[0]
    found = _effect_byte_address(sid, det)
    if not found:
        return sites[0]
    addr, zp = found
    needles = ((bytes((0xA5, addr)), bytes((0x24, addr))) if zp
               else (bytes((0xAD, addr & 0xFF, addr >> 8)),
                     bytes((0x2C, addr & 0xFF, addr >> 8))))
    for off in sites:
        window = d[max(0, off - 40):off]
        if any(n in window for n in needles):
            return off
    return sites[0]


def find_wave_program(sid: SidFile,
                      det: Optional[Detection] = None) -> tuple[int, int]:
    """(pointer-array offset, gating bit) for the byte-code program, or (-1, 0).

    Anchored on the fetch rather than on any one player's operands: the
    zero-page pointer the fetch dereferences must be the same one the array is
    loaded into, which is what ties the two together across 29 of 29 files that
    carry the interpreter. The gate is then the branch immediately above that
    load, and 0 where this walk does not recognise the shape -- an unread gate
    is reported as unread, never guessed, because emitting on a wrong bit would
    invent a program for every record carrying it.

    **Which fetch, in a file that has two, is `det`'s question** -- see
    `_wave_program_fetch_site`. Without a detection this is the file-wide
    reading, the first fetch in the file.

    **The store between the branch and the load may be zero page.** The walk
    stepped back a fixed three bytes for it, which is `STX abs` -- the form 28
    of the 29 use. Mega Apocalypse writes `STX $E4` (two bytes) and, one byte
    out, read no gate at all: its `LDA $EC / AND #$01 / BEQ` sits where the
    fixed step expects the middle of an operand. Both widths are tried now,
    which is a superset of the old rule and leaves the 28 unchanged. The same
    shape as `_burst_cutoff_start` (v0.5.210): a signature anchored at a fixed
    byte distance reads one dialect and silently declines the next.
    """
    off = _wave_program_fetch_site(sid, det)
    if off < 0:
        return -1, 0
    d = sid.data
    zp = d[off + 1]
    site = -1
    for k in range(max(0, off - 40), off):
        if (d[k] == 0xB9 and k + 4 < len(d)
                and d[k + 3] == 0x85 and d[k + 4] == zp):
            site = k
    if site < 0:
        return -1, 0
    at = sid.to_offset(d[site + 1] | (d[site + 2] << 8))
    if at < 0:
        return -1, 0
    # ...past the `STX save` the block opens with, then the branch. The store
    # is three bytes absolute or two zero page, so the branch opcode sits five
    # or four bytes back; absolute is tried first because it is what 28 of the
    # 29 files carry and a two-byte step could otherwise land inside its
    # operand.
    gate = 0
    for width in (3, 2):
        q = site - width - 2                 # the branch opcode
        if q < 2 or d[q] not in _WAVE_PROGRAM_BRANCH:
            continue
        if d[q - 2] == 0x29:                 # AND #bit
            gate = d[q - 1]
        elif d[q] in _WAVE_PROGRAM_SIGN_BRANCH:
            gate = 0x80
        if gate:
            break
    if not gate and d[off + 4] == 0xC9 and d[off + 5] == WAVE_PROGRAM_JUMP:
        # `AND #bit / BNE enter / JMP skip` -- the `$1003` dialect enters the
        # block by a taken branch over the JMP that leaves it (`1683 D0 03 /
        # 1685 4C 0E 17`), so the branch sits a JMP further back. Scoped to
        # the jump dialect, the only one known to enter that way: a wider
        # rescue would give a gate to files that read none (Mega_Apocalypse).
        for width in (3, 2):
            q = site - width - 5
            if (q >= 2 and d[q] == 0xD0 and d[q + 1] == 0x03
                    and d[q + 2] == 0x4C and d[q - 2] == 0x29):
                gate = d[q - 1]
                break
    return at, gate


def wave_program_has_jump(sid: SidFile,
                          det: Optional[Detection] = None) -> bool:
    """Whether the interpreter reads `$86 n` as a jump to opcode `n`.

    The `$1003` interleaved dialect's does (`WAVE_PROGRAM_FETCH_LOOP`); the 29
    files `WAVE_PROGRAM_FETCH` matches have no such opcode -- a `$86` there is
    an ordinary `>= $80` waveform.
    """
    off = _wave_program_fetch_site(sid, det)
    d = sid.data
    return (0 <= off and off + 5 < len(d)
            and d[off + 4] == 0xC9 and d[off + 5] == WAVE_PROGRAM_JUMP)


def wave_program_set_stores_wave(sid: SidFile,
                                 det: Optional[Detection] = None) -> bool:
    """Whether an absolute (`>= $80`) opcode also writes the STORED waveform.

    **The two opcode kinds share a cell in some players and not in others**
    (task wave-program-restore-releases-gate-early). The `$85` hold writes
    the stored cell `AND`ed with a gate mask that stays `$FF` until the
    note's own gate-off, so what the hold sounds is the stored cell, and
    which opcodes write it is the player's. Read off the `>= $80` path
    that follows the hold test (`WAVE_PROGRAM_FETCH`, `C9 85 D0 03 4C`):

        Pygmies_Revenge $1387   AE 41 16  LDX ctrl
                                9D 04 D4  STA $D404,X   ; the chip
                                48        PHA           ; <- keeps the byte
                                ...
                                68        PLA
                                9D 54 16  STA $1654,X   ; the stored cell

        Nemesis_the_Warlock $E316   AE D7 E4 / 9D 04 D4 / C8 ...  ; no PHA

    Pygmies, Kings of the Beach, Off the Cuff, Mr Meaner, Rikky, Rock Tells
    the Tale, After 8, One on One (first engine) and Powerplay's tune engine
    keep it (9 of the 29 files, v0.5.518); there the hold sounds the LAST
    opcode's waveform whichever kind it was -- Pygmies' `$0782` records end
    `set $80` and the original reads `$80` from the program's last frame to
    the next note. The other players' `set` writes the chip alone and the
    hold goes back to the last `< $80` opcode's.

    The block is read at the fetch site `_wave_program_fetch_site` names for
    this detection, so a file with two engines reads its own.
    """
    off = _wave_program_fetch_site(sid, det)
    if off < 0:
        return False
    start = off + 4
    if wave_program_has_jump(sid, det):
        # Past the `$86` block to the hold test: the `set` path that follows
        # it (`16C1 LDX ctrl / STA $D404,X / PHA ... PLA / STA $1A43,X`) stores
        # the stored cell, like the slide path does (`16DD STA $1A43,X`).
        hold = bytes((0xC9, WAVE_PROGRAM_HOLD, 0xD0, 0x03, 0x4C))
        at = sid.data.find(hold, start, start + 52)
        if at < 0:
            return False
        start = at
    blk = sid.data[start:start + 44]
    return re.match(rb"\xc9\x85\xd0\x03\x4c..(.{0,10}?)\x9d..\x48"
                    rb".{0,24}?\x68\x9d", blk, re.S) is not None


def wave_program_rest_bypass(sid: SidFile,
                             det: Optional[Detection] = None) -> bool:
    """Whether a bit-6 REST event bypasses the wave-program interpreter.

    **The stop condition of the program** (task ik-plus-record2-program-stop).
    IK+'s `$09F8` / `$08D8` programs run 6 frames of an 18-frame slot, and the
    trace says why: the event after the note is a rest (status byte bit 6,
    `$E549,X` reads `$43` where the note read `$81`), the stored waveform goes
    to `$08`, and the program index stops advancing -- the gate mask had
    already dropped to `$FE` three frames earlier and the program ran on
    through it. The interpreter's own prologue is the reason:

        E329  BD 49 E5  LDA $E549,X    ; THIS event's status byte
        E32C  29 40     AND #$40       ; bit 6 = a rest
        E32E  D0 58     BNE $E388      ; ...skips the interpreter altogether
        E330  AD 58 E7  LDA effect     ; the instrument's effect byte
        E333  29 08     AND #$08       ; the wave-program gate
        E335  F0 51     BEQ $E388
        E337  8E FA E5  STX save       ; <- `_wave_program_fetch_site`'s block
        E33A  B9 ED E9  LDA ptr,Y

    and the rest handler (`$E135`) has already written `$08` into the stored
    waveform, so nothing rewrites it until the next note. `$E388` is the
    arpeggio / vibrato / pulse code that follows the interpreter, which is why
    an ARPEGGIO instrument keeps stepping across a rest in the same player
    (voice 0 of the same trace) and a program does not.

    Read as `29 40 D0 rel` ending immediately before the effect load that the
    gate test reads, with the branch landing past the fetch. 20 of the 29
    corpus files carry it (historical, v0.5.553); the 9 without it (After 8,
    Kings of the Beach, Mr Meaner, Off the Cuff, One on One, Powerplay,
    Pygmies, Rikky, Rock Tells the Tale) test the gate first and have no such
    branch, and are not claimed.
    """
    off = _wave_program_fetch_site(sid, det)
    if off < 0:
        return False
    d = sid.data
    zp = d[off + 1]
    site = -1
    for k in range(max(0, off - 40), off):
        if (d[k] == 0xB9 and k + 4 < len(d)
                and d[k + 3] == 0x85 and d[k + 4] == zp):
            site = k
    if site < 0:
        return False
    for width in (3, 2):
        q = site - width - 2                 # the gate branch
        if q < 8 or d[q] not in _WAVE_PROGRAM_BRANCH:
            continue
        # The effect load sits before `AND #gate` (or directly before a sign
        # branch): `LDA abs` is three bytes, `LDA zp` two.
        after_load = q - 2 if d[q - 2] == 0x29 else q
        for e in (after_load - 3, after_load - 2):
            if e < 4 or d[e] not in (0xAD, 0xA5):
                continue
            if (d[e - 4], d[e - 3], d[e - 2]) != (0x29, 0x40, 0xD0):
                continue
            rel = d[e - 1] - 256 if d[e - 1] >= 0x80 else d[e - 1]
            if e + rel >= site:
                return True
    return False


def decode_wave_program(data: bytes, at: int, limit: int = 64,
                        jump: bool = False) -> list:
    """The program at file offset `at` as (opcode, waveform, operand) steps.

    `opcode` is "hold", "set" (absolute frequency high) or "slide" (a 16-bit
    downward step). Stops at the hold, at `limit` steps, or at the end of the
    data -- a program is not length-prefixed, so a truncated read is the only
    alternative to trusting a byte count nothing states.

    With `jump` (`wave_program_has_jump`) a `$86 n` is `("jump", 0, n)` and
    ends the read: the program continues at opcode `n`, counted from the
    start, and never reaches a hold. An `n` that does not name an opcode this
    read decoded is returned as is -- the caller declines it.
    """
    out: list = []
    i = at
    while len(out) < limit and i < len(data):
        op = data[i]
        if op == WAVE_PROGRAM_HOLD:
            out.append(("hold", 0, 0))
            return out
        if jump and op == WAVE_PROGRAM_JUMP:
            if i + 1 >= len(data):
                return out
            out.append(("jump", 0, data[i + 1]))
            return out
        if op >= 0x80:
            if i + 1 >= len(data):
                return out
            out.append(("set", op, data[i + 1]))
            i += 2
        else:
            if i + 2 >= len(data):
                return out
            out.append(("slide", op, data[i + 1] | (data[i + 2] << 8)))
            i += 3
    return out


# The "sfx" shape's payload, Trans-Atlantic $0C4A and six more files:
#
#     0C2E  AD FB 0E  LDA effect      ; the CURRENT INSTRUMENT's effect byte
#     0C31  10 2D     BPL skip        ; bit $80 clear -> nothing
#     0C33  AD AF 0F  LDA $0FAF       ; this voice's frame counter (INC $0FAD,X)
#     0C36  C9 01     CMP #$01
#     0C38  F0 10     BEQ fire
#     ...   C9 06     CMP #$06        ; ...and the counter wraps here
#     0C4A  A9 38     LDA #$38
#     0C4C  8D 0F D4  STA $D40F       ; frequency HIGH -- a constant, not the note
#     0C4F  A9 81     LDA #$81
#     0C51  8D 12 D4  STA $D412       ; ...and noise
#     0C54  A9 50     LDA #$50 / STA $D416
#     0C59  A9 2F     LDA #$2F / STA $D418
#
# **This is a drum, and it is music.** It was read as the game's own sound
# effect and left unconverted on the grounds that it keys off global state; the
# gate is the instrument's effect byte -- the very cell `_effect_byte_address`
# locates -- and `$0FAF` is not global, it is `$0FAD,X` for the third voice.
# Seven of the nine files classified "sfx" carry this block byte for byte apart
# from the pitch, which is $48 in six of them and $38 in Trans-Atlantic.
#
# It matters because the noise is at a *fixed* pitch. Trans-Atlantic's traces
# read `41 05CE / 81 38CE / 81 15EB / 41 05CE` -- the note, then two frames of
# noise an octave and a half above it, then the note again. A conversion that
# sounds noise at the note's own $05CE writes the register and makes no sound:
# the SID's noise is an LFSR clocked by the frequency, so pitch is not a
# refinement here, it is the difference between a drum and silence.
SFX_DRUM_SHAPE = "A9 ?? 8D ?? D4 A9 81 8D ?? D4"
# The same block on a player that writes a SHADOW SID instead of the chip. IK+
# `$E41C` is the documented shape byte for byte -- same opcodes, same branch
# offsets (`10 2D`, `F0 10`, `C9 01`, `C9 06`), same immediates in the same
# order -- except that its two stores are `8D F2 E5` / `8D F5 E5`. The store
# TARGET is therefore wildcarded, which makes the shape a superset of
# `SFX_DRUM_SHAPE`: it matches all 13 files that form already reads, at the
# same offset. It is consulted ONLY where the direct form found nothing.
# The `A9 ?? 8D 16 D4` tail is the anchor that keeps it specific -- two
# `LDA #imm / STA abs` pairs alone occur all over the corpus, and the $D416
# write immediately after them is what makes this the drum's block.
SFX_DRUM_SHADOW_SHAPE = "A9 ?? 8D ?? ?? A9 81 8D ?? ?? A9 ?? 8D 16 D4"
# The per-frame flush, and the only thing in the file that says where a shadow
# SID begins. `_rest_silence_kind`'s docstring already records it: IK+ writes
# `$E5E7,Y`/`$E5E4,Y`/`$E5E3,Y` where ACE_II writes `$D404,Y`/`$D401,Y`/
# `$D400,Y` -- control, frequency high, frequency low, three indexed stores
# separated by `LDA abs,X`.
SFX_SHADOW_FLUSH_SHAPE = "99 ?? ?? BD ?? ?? 99 ?? ?? BD ?? ?? 99 ?? ??"


def sid_image_base(sid: SidFile) -> int:
    """Where this player's SID image starts -- $D400, or a RAM shadow. -1 if
    the flush is not found or its three targets are not `b+4`, `b+1`, `b+0`.

    **Verified by arithmetic rather than trusted from a match**, which is what
    separates this from a pattern that happens to fit: the three stores must
    name the control, frequency-high and frequency-low registers of one voice,
    in that order. Measured over the 16 corpus files carrying the bit-$80 sfx
    drum it returns **$D400 on the 15 that write the chip and $E5E3 on IK+** --
    so it gives the right answer on every file that does not need it, which is
    the check that it reads the player rather than matching a coincidence.
    """
    off = search_file(sid.data, SFX_SHADOW_FLUSH_SHAPE)
    if off < 0:
        return -1
    d = sid.data
    if off + 15 > len(d):
        return -1
    ctrl = d[off + 1] | d[off + 2] << 8
    freq_hi = d[off + 7] | d[off + 8] << 8
    freq_lo = d[off + 13] | d[off + 14] << 8
    if freq_hi != freq_lo + 1 or ctrl != freq_lo + 4:
        return -1
    return freq_lo


def _find_sfx_drum(sid: SidFile, det: Detection) -> tuple[int, int, int]:
    """(frequency high byte, voice, frames between hits) for the bit-$80 drum.

    (-1, -1, -1) unless the block is found *and* its two stores name the
    frequency-high and control registers of one and the same voice -- the check
    that makes this a reading rather than a pattern that happens to match.
    """
    d = sid.data
    off = search_file(d, SFX_DRUM_SHAPE)
    if off >= 0:
        # The direct form: the stores' LOW bytes are the register offsets,
        # because the base is $D400 and $D4xx wraps inside one page.
        freq_reg, ctrl_reg = d[off + 3], d[off + 8]
    else:
        # **The shadow form, consulted only here.** A player that writes a RAM
        # image of the SID spells the same two stores with a different base,
        # and the base cannot be read off the pair -- `base + 1 + 7v` and
        # `base + 4 + 7v` are 3 apart for EVERY voice, so `$E5F2`/`$E5F5` is
        # voice 2 of a SID at `$E5E3` and voice 0 of one at `$E5F1`. It comes
        # from the per-frame flush instead (`sid_image_base`), and the offsets
        # are then computed against it so the same-voice check below runs
        # unchanged.
        off = search_file(d, SFX_DRUM_SHADOW_SHAPE)
        if off < 0:
            return -1, -1, -1
        base = sid_image_base(sid)
        if base < 0:
            return -1, -1, -1
        freq_reg = (d[off + 3] | d[off + 4] << 8) - base
        ctrl_reg = (d[off + 8] | d[off + 9] << 8) - base
        if not (0 <= freq_reg <= 0x18 and 0 <= ctrl_reg <= 0x18):
            return -1, -1, -1
    # $D401 + 7v is the frequency high byte, $D404 + 7v the control register.
    if (freq_reg - 0x01) % 7 or (ctrl_reg - 0x04) % 7:
        return -1, -1, -1
    voice = (freq_reg - 0x01) // 7
    if voice != (ctrl_reg - 0x04) // 7 or not 0 <= voice <= 2:
        return -1, -1, -1
    # The period is the `CMP #n` the counter wraps on, a little above the
    # `CMP #$01` that fires it. Reported as 0 rather than guessed if absent.
    period = 0
    for k in range(max(0, off - 32), off):
        if d[k] == 0xC9 and d[k + 2:k + 3] and d[k + 1] > 1:
            period = d[k + 1]
    return d[off + 1], voice, period


# The drum's trigger cell, as the player spells it:
#     A5 EC  LDA effect / 10 1C BPL out      (the effect byte's own load)
#     A5 BE  LDA cell   / C9 01 F0 0A        (fire at 1)
#     C9 06  CMP #period / 90 12 BCC out     (below the period: carry on)
#     A9 00  LDA #0 / 85 BE STA cell         (past it: start over)
# Offsets are past the effect-byte load.
SFX_CELL_SHAPE = "10 ?? A5 ?? C9 01 F0 ?? C9 ?? 90 ?? A9 00 85 ??"
SFX_CELL_AT_LOAD = 3
SFX_CELL_AT_STORE = 15


def find_sfx_cell(sid: SidFile, det: Detection) -> int:
    """The zero-page cell the bit-$80 drum counts its period on, or -1.

    Read only in its zero-page spelling, and only where the cell the drum
    loads and the cell it zeroes are one byte. `_find_effect_bit80` calls this
    cell "global"; in Mega Apocalypse it is `$BE`, which is ALSO voice 3's
    frame counter (`$BC,X` with X = 2): a drum playing on ANY voice zeroes
    voice 3's counter every `period` frames, so its counter never reaches a
    fall record's threshold (`counter_fall` reads that).
    """
    found = _effect_byte_address(sid, det)
    if not found:
        return -1
    addr, zp = found
    if not zp:
        return -1
    off = search_file(sid.data, f"A5 {addr:02X} {SFX_CELL_SHAPE}")
    if off < 0:
        return -1
    b = off + 2
    cell = sid.data[b + SFX_CELL_AT_LOAD]
    return cell if sid.data[b + SFX_CELL_AT_STORE] == cell else -1


# The tail of the sfx drum's fire block: the two stores that follow the
# `SFX_DRUM_SHAPE` pair, `LDA #cutoff / STA $D416 / LDA #mode / STA $D418`.
# Nineteen `$948A`: `$48 -> $D40F`, `$81 -> $D412`, `$60 -> $D416`,
# `$2F -> $D418`. The `$D418` immediate's bits 4-6 are the passband the drum
# sets for ONE frame (bandpass), and every other frame of a record carrying the
# effect writes `LDY #$1F / STY $D418` back (lowpass).
SFX_DRUM_BANDPASS_TAIL = "A9 ?? 8D 16 D4 A9 ?? 8D 18 D4"


def find_sfx_drum_bandpass(sid: SidFile) -> tuple[int, int]:
    """(passband bits, cutoff high byte) the sfx drum's fire block writes.

    (-1, -1) unless the `SFX_DRUM_SHAPE` pair is found AND the ten bytes
    directly after it are the `$D416` / `$D418` stores. Anchored on the drum's
    own block rather than searched for alone, because `FILTER_EFFECT_CUTOFF_SHAPE`
    followed by a mode write also spells the player's ordinary filter set-up,
    and a bare scan would take that for the drum. The shadow form (IK+, whose
    pair is two stores into RAM) is read through `SFX_DRUM_SHADOW_SHAPE`,
    consulted only where the direct form found nothing; its tail is the same
    ten bytes behind the pair (this docstring said it was not, which it is).

    The bits are returned as the `$D418` carries them (`$20` for bandpass), the
    form `FILT_SET_PARAMS | passband` and `FilterInfo.passband` use. 0 is
    refused: a mode write with no passband selected is a volume write, not a
    filter blip.
    """
    d = sid.data
    off = search_file(d, SFX_DRUM_SHAPE)
    if off < 0:
        # The shadow form (IK+): its pair is two stores into a RAM image, but
        # each is still `LDA #imm / STA abs` (5 bytes), so the tail sits the
        # same ten bytes behind it. The shadow shape already ends on the
        # `$D416` store, which anchors it as the drum's block.
        off = search_file(d, SFX_DRUM_SHADOW_SHAPE)
    if off < 0 or off + 20 > len(d):
        return -1, -1
    t = off + 10
    if not match_at(d, t, SFX_DRUM_BANDPASS_TAIL):
        return -1, -1
    passband = d[t + 6] & 0x70
    if not passband:
        return -1, -1
    return passband, d[t + 1]


def find_sfx_drum_shadow_spike(sid: SidFile) -> int:
    """The drum's `$D416` write where the fire block is the SHADOW form, else -1.

    IK+'s drum notes hold one hit each (1077 of 1231 hits are the only hit of
    their note, `-t 180`), and the player restarts the note's filter
    accumulator at every note, so the cutoff after the hit's spike is a
    constant: `goatwriter._sfx_bandpass_block` can write it as an absolute
    row. The direct form's notes sustain up to ~20 hits and keep the
    unspiked sweep (the docstring there).
    """
    d = sid.data
    if search_file(d, SFX_DRUM_SHAPE) >= 0:
        return -1
    return find_sfx_drum_bandpass(sid)[1]


def _find_effect_bit80(sid: SidFile, det: Detection) -> tuple[str, int]:
    """("sfx"|"program"|"pitch"|"", pointer-array offset): what bit $80 drives.

    Bit $80 belongs to the eight-flag reading of +7 (see below), and the one
    thing every earlier note about it got wrong is treating it as *one* block.
    All 12 corpus files that test it reach it the same way -- `LDA effect /
    BPL` -- and then do three unrelated things:

    **"sfx", 9 files.** IK+ `$E41A`, Bangkok Knights `$8488`, Mega Apocalypse
    `$4E43`, Nineteen `$946E`, Pandora `$F81E`, Ricochet `$946D`, Star Paws
    `$B3F9`, Thundercats `$F17E`, Trans-Atlantic Balloon `$0C2E`. A *global*
    state cell -- not per voice, not per instrument -- is compared against 1
    and then against 6, 8 or 9, and the arms write fixed constants into
    `$D40F` (voice-3 frequency high, `$48`/`$38` -- CORRECTED here from an
    earlier "cutoff high" mislabel: under `_find_sfx_drum`'s own arithmetic
    (`$D401 + 7v` is a voice's frequency high byte, `$D404 + 7v` its control
    register), `(0x0F - 0x01) % 7 == 0` and `(0x0F - 0x01) // 7 == 2`, the
    same voice as `$D412` two entries on. The actual filter cutoff-high
    register is `$D416`, labelled correctly below), `$D412` (voice-3
    control, `$81` = noise + gate), `$D416` (cutoff high, `$60`/`$50`) and
    `$D418` (volume, `$2F`/`$1F`), zeroing the cell when it runs past the
    end. IK+ writes two of them into its own code (`$E5F2`, `$E5F5`) rather
    than to the chip; Ricochet's arms are `LDA #$00` with the writes
    stripped out of the rip entirely.

    That is the game's noise -- an explosion or a hit -- triggered by code
    that is not in the SID file at all: a *global* state cell, not per
    voice, not per instrument, that seizes voice 3 and the master volume.

    **"is not music, and must not be converted" is SUPERSEDED, and the
    sentence stays rather than being deleted, so a reader who meets it
    elsewhere finds the correction.** `_sfx_drum_entries`
    (`goatwriter.py`) later read this same shape as a per-voice drum hit
    rather than an inexpressible game event, and `--sfx-drum` ships as a
    conversion option -- adopted on 7 of the corpus's 89 songs (re-taken
    from `presets.json` at v0.5.454; re-take again before citing, since
    both the corpus size and the adoption count move across versions):
    Bangkok Knights, Mega Apocalypse, Nineteen, Pandora, Star Paws,
    Thundercats, Trans-Atlantic Balloon Challenge. What was right here is
    the state-machine reading above (global, not per-instrument); what was
    wrong was the conclusion drawn from it. This probe still exists to
    identify the shape -- it no longer exists to say the shape cannot be
    converted.

    **"program", 2 files.** ACE II `$E357`, Auf Wiedersehen Monty `$E743`. A
    16-bit pointer per instrument, from an array strided like the records
    (`LDA $E624,Y / LDA $E625,Y`, the same `Y = i * instr_stride`), into a
    byte-code program stepped one entry per frame by a per-voice program
    counter (`$EBC7,X`). An entry >= $80 is `$85` -- hold here, the counter is
    not advanced -- or a two-byte (waveform -> `$D404`, next byte -> `$D401`
    frequency high) pair. An entry < $80 is three bytes: a waveform into the
    voice's own waveform cell, then a 16-bit `SBC` of the following two bytes
    off the voice's frequency. This one *is* a wavetable, and Goattracker can
    carry the waveform half exactly; the pitch half is a raw frequency delta
    where Goattracker's right column is a note, so it can only be approximated.

    **"pitch", 1 file.** Delta `$C1EC`. A per-voice counter (`$C351,X`) is
    decremented, and on expiry reloaded from `$C43E,Y` while `$C43F,Y` is
    added to the voice's frequency-high cell (`$C34B,X`) -- a stepped sweep in
    the same family as the vibrato of section 7.ee, but table-walked.

    Nothing here is written to the output. The reading ships and the encoding
    does not, for the reason `_find_two_stage` records: resolve what the byte
    means from the 6502, then decide separately, by measurement, whether the
    target format should carry it.
    """
    found = _effect_byte_address(sid, det)
    if not found:
        return "", -1
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    llen = 2 if zp else 3
    data = sid.data

    # The pointer-array shape. The two `B9`s must read consecutive bytes of the
    # same array (low then high) into consecutive zero-page cells, and the
    # program byte itself is fetched indirectly through them.
    off = search_file(
        data,
        f"{load} 10 ?? 8E ?? ?? B9 ?? ?? 85 ?? B9 ?? ?? 85 ?? "
        f"BD ?? ?? A8 B1 ?? 10 ??")
    if off >= 0:
        lo = data[off + llen + 6] | (data[off + llen + 7] << 8)
        hi = data[off + llen + 11] | (data[off + llen + 12] << 8)
        zp_lo, zp_hi = data[off + llen + 9], data[off + llen + 14]
        at = sid.to_offset(lo)
        if hi == lo + 1 and zp_hi == zp_lo + 1 and 0 <= at < len(data):
            return "program", at
        return "program", -1

    # Delta's counter/delta table: DEC the per-voice counter, and only on the
    # frame it goes negative reload it and add the paired byte to the voice's
    # frequency cell. The `18 79` (CLC / ADC abs,Y) is what separates it from
    # every reload-a-counter block that does not move pitch.
    if search_file(
            data,
            f"{load} 10 ?? AC ?? ?? DE ?? ?? 10 ?? B9 ?? ?? 9D ?? ?? "
            f"BD ?? ?? 18 79 ?? ?? 9D ?? ??") >= 0:
        return "pitch", -1

    # The sound effect: bit $80 set, then a *global* cell (absolute or
    # zero-page, never indexed) compared against a constant. Deliberately loose
    # about what the arms write -- IK+ patches its own code and Ricochet's arms
    # are empty -- because the shape being matched is "a global state machine",
    # which is already enough to know this is not per-instrument music.
    for state in ("AD ?? ??", "A5 ??"):
        if search_file(data, f"{load} 10 ?? {state} C9 ?? F0 ??") >= 0:
            return "sfx", -1
    return "", -1


# --- The same byte, a second format ----------------------------------------
#
# _find_effect_routines reads +7 as Warhawk does: four flags in the low nibble
# and an arpeggio interval in the high one, taken with `LSR x4`. That is not
# the only format. Across the corpus the two readings are cleanly disjoint --
# 13 files take the high nibble as a number and 41 test $10/$20/$40/$80 as
# single bits, and **no file does both**. In that second family +7 is eight
# flags, and bit $04 is not an arpeggio at all.
#
# IK+ $E38B, which 43 files share byte-for-byte in shape -- a 44th, Mega
# Apocalypse, spells the same block with its per-voice cells in zero page
# (TWO_STAGE_SHAPE_ZP below):
#
#     E38B  29 04     AND #$04
#     E38D  F0 14     BEQ out
#     E38F  BD FC E7  LDA counter,X     ; per-voice, set at note start
#     E392  F0 09     BEQ expired
#     E394  DE FC E7  DEC counter,X
#     E397  B9 EE E9  LDA attack,Y      ; still running -> the attack waveform
#     E39A  4C A0 E3  JMP store
#     E39D  B9 77 E9  LDA $E977,Y       ; expired  -> instrument +2
#     E3A0  9D 8F E5  STA wavslot,X
#
# `$E977` is the instrument's own +2, the waveform H2G already emits, so the
# only new datum is the attack waveform and how long it lasts. Both live in a
# second 8-byte-per-instrument array that runs parallel to the records and is
# indexed by the same `Y = i * stride`: attack at its +1, duration at its +3.
#
# The duration is resolved a second, independent way and the two are required
# to agree. At note start the player pushes three record fields and pops them
# into per-voice slots, and the last thing pushed is the first thing popped --
# into the very counter this block decrements (IK+ $E16E / $E18A):
#
#     E160  BD 75 E9 / 99 E5 E5 / 48     LDA instr+0,X / STA / PHA
#     E167  BD 76 E9 / 99 E6 E5 / 48     LDA instr+1,X / STA / PHA
#     E16E  BD F0 E9 / 48                LDA duration,X / PHA
#     ...
#     E18A  68 / 9D FC E7                PLA / STA counter,X
#
# Corpus-wide that push chain names exactly `attack + 2` in **44 files out of
# 44**. Requiring both is what makes this a reading rather than an inference:
# a player that matches the block but keeps its duration elsewhere is skipped
# instead of being given a made-up one.
TWO_STAGE_SHAPE = ("{load} 29 04 F0 ?? BD ?? ?? F0 ?? DE ?? ?? "
                   "B9 ?? ?? 4C ?? ?? B9 ?? ?? 9D ?? ??")
# Mega Apocalypse $4DDA is the same block with its three per-voice cells in
# zero page, so those instructions are a byte shorter -- `B5 E0` / `D6 E0` /
# `95 C6` where the shape above reads `BD ?? ??` / `DE ?? ??` / `9D ?? ??`.
# Nothing else moves: both `LDA table,Y` loads are still absolute and the push
# chain still names attack+2, so the file passes the same second reading every
# other member of the family does. It is the *only* corpus file this spelling
# matches and it matches none of the absolute one, which is what makes it a
# second spelling rather than a looser pattern. The attack operand sits at +11
# instead of +13, hence `attack_at` below.
TWO_STAGE_SHAPE_ZP = ("{load} 29 04 F0 ?? B5 ?? F0 ?? D6 ?? "
                      "B9 ?? ?? 4C ?? ?? B9 ?? ?? 95 ??")
# Go_Go_Dash $170E. The interleaved dialect's spelling, and it diverges from
# the absolute form by ONE INSTRUCTION: where that one reaches the store with
# `4C ?? ??` (JMP), this one writes the attack waveform into an operand --
# `8D ?? ??`, a self-modify -- and falls through. Every byte before it is
# identical, branch offsets included. The block is the same block; only its
# exit differs, so `attack_at` is the absolute form's 13.
#
# Consulted ONLY where the two shapes above matched nothing, and the corpus
# says that is not a formality: over 95 files this spelling matches **6 and
# none of the 44** the absolute form already reads. Disjoint populations are
# what make it a second spelling rather than a looser pattern -- the same
# standard TWO_STAGE_SHAPE_ZP is held to.
TWO_STAGE_SHAPE_ILV = ("{load} 29 04 F0 ?? BD ?? ?? F0 ?? DE ?? ?? "
                       "B9 ?? ?? 8D ?? ??")
# LDA instr+0,X / STA .. / PHA / LDA instr+1,X / STA .. / PHA / LDA dur,X / PHA
TWO_STAGE_PUSH = "BD ?? ?? 99 ?? ?? 48 BD ?? ?? 99 ?? ?? 48 BD ?? ?? 48"
# The same confirmation for a player whose push chain is INTERRUPTED.
# `TWO_STAGE_PUSH` is one contiguous run of three loads; the interleaved engine
# separates its third by 34 bytes of conditional self-modify and an X
# save/restore (Go_Go_Dash pushes at $0765/$076C then, after that block, at
# $0788). The chain therefore matches nowhere in all six of those files while
# the fact it exists to establish -- the duration is pushed, from attack+2 --
# is TRUE in every one.
#
# So anchor on the instruction that NAMES the address instead of on the
# arithmetic in front of it. This is formatted with the *expected* operand, so
# it cannot discover a duration, only confirm one: a file whose push names some
# other cell does not match, exactly as a chain whose third load disagreed
# would have failed the `cand == attack + 2` test.
TWO_STAGE_PUSH_ANCHORED = "BD {lo:02X} {hi:02X} 48"


WAVE_ALT_SHAPE = ("{load} 29 02 F0 ?? AC ?? ?? BD ?? ?? 29 01 F0 ?? "
                  "B9 ?? ?? 4C ?? ?? B9 ?? ?? 9D ?? ??")
# Hollywood or Bust $0774. Same alternation, two differences: the counter is
# global (`AD`, not `BD ..,X`) and the alternate is derived from the voice's
# own waveform -- `AND #$07 / ORA #$80`, noise keeping the control bits --
# rather than read from a table. The `STA $D404,Y` at the end is what makes it
# specific: this block writes the chip itself.
WAVE_ALT_NOISE_SHAPE = ("{load} 29 02 F0 ?? AD ?? ?? 29 01 F0 ?? "
                        "BD ?? ?? 29 07 09 80 4C ?? ?? BD ?? ?? 99 04 D4")
# ... and the nibble arpeggio straight after it (Hollywood or Bust $0792,
# Chicken Song $1392), on the same global counter:
#
#     077B  LDA $09A2 / AND #$01 / BEQ own    ; the alternation: odd -> noise
#     0792  LDA effect / AND #$04 / BEQ out
#     0799  LDA effect / LSR x4 / STA $07BA   ; the nibble -> the SBC operand
#     07A3  LDY #$04 / CMP #$0C / BEQ / LDY #$01 / STY $07B2  ; the mask
#     07AE  LDA $09A2 / AND #mask / BNE note  ; set -> the note itself
#     07B5  LDA note,X / SEC / SBC #nibble    ; clear -> the note lowered
#
# The two `LDA`s name one cell, which is what the backreference-free search
# cannot say: the counter's bytes are captured from the first and the second
# is matched against them in `_wave_alt_arp` -- so at mask $01 the lowered
# note sounds on the record's own waveform's frames and the note on the
# noise frames. Measured on the original, Hollywood_or_Bust sub 2 record 9
# (effect $D6, nibble 13): `0C4E/11 1A13/81 0C4E/11 1A13/81` on all 124
# onsets.
WAVE_ALT_ARP_SHAPE = ("{load} 29 02 F0 ?? AD ?? ?? 29 01 F0 ?? "
                      "BD ?? ?? 29 07 09 80 4C ?? ?? BD ?? ?? 99 04 D4 "
                      "{load} 29 04 F0 ?? {load} 4A 4A 4A 4A 8D ?? ?? "
                      "A0 ?? C9 ?? F0 02 A0 ?? 8C ?? ?? AD ?? ?? 29 ?? D0")


def _wave_alt_arp(data: bytes, load: str) -> bool:
    """WAVE_ALT_ARP_SHAPE matched, its two counter loads naming one cell."""
    shape = WAVE_ALT_ARP_SHAPE.format(load=load)
    at = search_file(data, shape)
    if at < 1:
        return False
    n = len(shape.split())
    first = at + len(load.split()) + 5        # AD lo hi after `29 02 F0 ??`
    last = at + n - 5                         # AD lo hi before `29 ?? D0`
    return data[first:first + 2] == data[last:last + 2]


def _find_wave_alternate(sid: SidFile, det: Detection) -> int:
    """File offset of bit $02's alternate-waveform table, or -1.

    **Bit $02 is the rise in Warhawk's dialect and something else here.**
    W_A_R $E759, and the same block in 21 corpus files:

        E759  LDA effect / AND #$02 / BEQ out
        E760  LDY voice
        E763  LDA counter,X / AND #$01 / BEQ alt   ; a per-voice frame counter
        E76A  LDA instr+2,Y                        ; the record's own waveform
        E76D  JMP store
        E770  alt: LDA alttbl,Y                    ; the alternate
        E773  store: STA wavecell,X

    So the voice's waveform alternates every frame between the record's `+2`
    and a second per-instrument table. In all 21 files the alternate is `$81`
    -- noise with the gate on -- so what this sounds is a noise frame every
    other frame, under the note.

    **Anchored on the first operand being the records' own `+2`.** That is
    what ties the block to this instrument table rather than to any
    `AND #$02` that happens to be followed by two indexed loads; the second
    operand is then the table this returns.

    The phase is reproducible even though the counter is free-running: the
    note's first frame is spent by the init path (section 7.www), and W_A_R's
    205 onsets of instrument $0900 all read `tri tri noi tri` -- one shape,
    no distribution at all.
    """
    found = _effect_byte_address(sid, det)
    if not found or det.instr_start < 0:
        return -1
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    i = search_file(sid.data, WAVE_ALT_SHAPE.format(load=load))
    if i <= -1:
        return -1
    data = sid.data
    p = i + len(load.split())
    if p + 23 >= len(data):
        return -1
    own = data[p + 15] | data[p + 16] << 8
    alt = data[p + 21] | data[p + 22] << 8
    instr_cpu = sid.to_address(det.instr_start)
    if own != instr_cpu + 2:            # not this instrument table's +2
        return -1
    off = alt - instr_cpu + det.instr_start
    span = max(det.instr_used, 0) * det.instr_stride
    if not (0 <= off and off + span <= len(data)):
        return -1
    return off


# Ninja $CAFD -- bit $02 read a third way, and the first mechanism in this
# project whose parameters are per *voice*:
#
#     CAFD  LDA effect / AND #$02 / BEQ out
#     CB04  LDA counter,X        ; frames since this voice's note started
#     CB07  CMP thresh,X         ; ...against a per-voice threshold
#     CB0A  BCS +                ; past it -> the record's own waveform
#     CB0C  LDA alt,X            ; ...before it -> a per-voice alternate
#     CB0F  JMP ++
#     CB12  + LDA wave,X         ; the voice's current waveform cell
#     CB15  ++ AND mask,X / STA $D404,Y
#
# `alt` and `thresh` are three bytes each and nothing in the file writes
# either, so they are static player data: `11 81 15` and `04 06 04`. The
# indexed *compare* is what makes the block unambiguous -- `DD` reads a table
# rather than an immediate, which is what says the threshold is per voice and
# not a constant.
VOICE_TWO_STAGE_SHAPE = ("{load} 29 02 F0 ?? BD ?? ?? DD ?? ?? B0 ?? "
                         "BD ?? ?? 4C ?? ?? BD ?? ?? 3D ?? ??")
# The voices are three, so the tables are three bytes. Read as such rather
# than as `instr_used * instr_stride`: this is the one family here whose
# effect parameters are not indexed by the instrument.
VOICES = 3


def _find_voice_two_stage(sid: SidFile, det: Detection):
    """(alt table, threshold table) file offsets for bit $02, or (-1, -1).

    **Per voice, not per instrument.** Every other effect table this module
    locates is indexed by `i * instr_stride`; these two are indexed by the
    voice the player is servicing, so one instrument sounds a different attack
    on each voice it is played on. What that costs the emitter is a map from
    instrument to voice, which `patterns.instrument_voices` builds from the
    orderlists -- see `goatwriter._voice_two_stage_entries`.

    **Consulted only where `_find_wave_alternate` found nothing**, the same
    rule `find_relocation` and `INSTRUMENT_INDEX_SHAPE` follow: both read bit
    $02 and a file matching both would be ambiguous about which one the bit
    means. The shapes are in fact disjoint -- the alternation tests the
    counter's low bit with `AND #$01` where this compares the whole counter
    against a table -- so the gate has never fired; it is there so that a
    future dialect matching both is refused rather than silently given this
    reading.

    The counter's address is checked against an `INC counter,X` somewhere in
    the file. Without it `BD ?? ?? DD ?? ??` is just two indexed loads, and
    what makes this a two-stage attack rather than an arbitrary comparison is
    that the left-hand side counts frames.
    """
    found = _effect_byte_address(sid, det)
    if not found:
        return -1, -1
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    i = search_file(sid.data, VOICE_TWO_STAGE_SHAPE.format(load=load))
    if i <= -1:
        return -1, -1
    data = sid.data
    p = i + len(load.split())
    if p + 23 >= len(data):
        return -1, -1
    counter = data[p + 5] | data[p + 6] << 8
    thresh = data[p + 8] | data[p + 9] << 8
    alt = data[p + 13] | data[p + 14] << 8
    if search_file(data, "FE %02X %02X" % (counter & 0xFF, counter >> 8)) <= -1:
        return -1, -1                   # nothing increments it: not a counter
    alt_off, thresh_off = sid.to_offset(alt), sid.to_offset(thresh)
    for off in (alt_off, thresh_off):
        # Parenthesised, for the reason `_find_two_stage` spells out: without
        # the brackets this rejects only a negative offset that is also in
        # range, i.e. nothing, and lets a table past EOF through.
        if not (0 <= off and off + VOICES <= len(data)):
            return -1, -1
    return alt_off, thresh_off


# Ninja $CADD, 25 bytes above the block above and the same idea in the other
# axis: this is `wave_alternate` with a per-*voice* table.
#
#     CADD  LDA effect / AND #$01 / BEQ out
#     CAE4  LDA counter,X / AND #$01 / BEQ own   ; the per-note frame counter
#     CAEB  LDA alt,X                            ; odd  -> a per-voice alternate
#     CAEE  JMP store
#     CAF1  own: LDA wave,X                      ; even -> the voice's own
#     CAF4  store: AND mask,X / LDY voice / STA $D404,Y
#
#     alt  $CC60   81 81 81      noise, gate on
#
# **The branch runs the other way round from W_A_R's.** There `AND #$01 / BEQ`
# jumps to the alternate and falls through to the record's own; here it jumps
# to the record's own and falls through to the alternate. The counter reads 1
# on the first call that reaches the block (the note-start path skips it), so
# the note's second call sounds the *alternate* -- which is what
# `_wave_alternate_entries(alt_first=True)` encodes, and what Ninja's voice 1
# measures: `41` on the onset frame and `81` on the next.
VOICE_WAVE_ALT_SHAPE = ("{load} 29 01 F0 ?? BD ?? ?? 29 01 F0 ?? "
                        "BD ?? ?? 4C ?? ?? BD ?? ?? 3D ?? ??")


def _find_voice_wave_alternate(sid: SidFile, det: Detection) -> int:
    """File offset of bit $01's per-voice alternate table, or -1.

    The sibling of `_find_voice_two_stage`, and read on the same terms: two
    indexed loads off a per-note frame counter that something in the file
    increments, with the table three bytes long because the voices are three.

    **Consulted only where the drum block is absent.** Bit $01 is the
    percussive drum in Warhawk's dialect (`det.effect_drum`), which is a
    decoded, emitted and measured reading of the same bit; a file matching
    both would be ambiguous and the established one wins. No corpus file
    matches both -- the shapes are disjoint, this one testing the counter's
    low bit where the drum block tests nothing -- so the gate has never
    fired. It is there so a future dialect is refused rather than silently
    given this reading, the rule `_find_voice_two_stage` follows against
    `wave_alternate`.
    """
    if det.effect_drum:
        return -1
    found = _effect_byte_address(sid, det)
    if not found:
        return -1
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    i = search_file(sid.data, VOICE_WAVE_ALT_SHAPE.format(load=load))
    if i <= -1:
        return -1
    data = sid.data
    p = i + len(load.split())
    if p + 22 >= len(data):
        return -1
    counter = data[p + 5] | data[p + 6] << 8
    alt = data[p + 12] | data[p + 13] << 8
    if search_file(data, "FE %02X %02X" % (counter & 0xFF, counter >> 8)) <= -1:
        return -1                       # nothing increments it: not a counter
    off = sid.to_offset(alt)
    if not (0 <= off and off + VOICES <= len(data)):
        return -1
    return off


# Ninja $CB1E, 33 bytes below bit $01's block above and the third per-voice
# reading in this player -- bit $04's arpeggio:
#
#     CB1E  LDA effect / AND #$04 / BEQ out
#     CB25  LDA counter,X / AND mask,X / BEQ own  ; the per-note frame counter
#     CB2D  LDA note,X / CLC / ADC interval,X     ; nonzero -> note + interval
#     CB34  JMP fetch
#     CB37  own: LDA note,X                       ; zero    -> the played note
#     CB3A  fetch: ASL / TAY / LDA freqtable,Y ... STA $D401,Y
#
#     interval $CC69  FB FB 20     -5, -5, +32 semitones
#     mask     $CC6C  03 03 01
#
# Neither arpeggio shape in `_find_effect_routines` matches it: the nibble form
# shifts the effect byte for its interval and the fixed form loads the counter
# with `AD` and adds an immediate, where this one masks the counter with an
# indexed `AND` and adds an indexed table byte. So `effect_arp` stays False and
# a record setting bit $04 here was converted as a plain note: Ninja's voice 2
# record 9 (`$380A`, effect `$54`) holds one pitch where the player sounds the
# note a fourth below on three working calls in four.
VOICE_ARP_SHAPE = ("{load} 29 04 F0 ?? BD ?? ?? 3D ?? ?? F0 ?? "
                   "BD ?? ?? 18 7D ?? ?? 4C ?? ?? BD ?? ?? 0A A8")


def _find_voice_arp(sid: SidFile, det: Detection):
    """(interval table, mask table) file offsets for bit $04, or (-1, -1).

    Read on the terms `_find_voice_two_stage` sets: the counter must be
    something the file increments (`INC counter,X`), and both tables must be
    three bytes inside the image, because the voices are three. Consulted
    only where neither arpeggio dialect `_find_effect_routines` reads was
    found, so a file is never given two readings of one bit.
    """
    if det.effect_arp:
        return -1, -1
    found = _effect_byte_address(sid, det)
    if not found:
        return -1, -1
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    i = search_file(sid.data, VOICE_ARP_SHAPE.format(load=load))
    if i <= -1:
        return -1, -1
    data = sid.data
    p = i + len(load.split())
    if p + 31 >= len(data):
        return -1, -1
    counter = data[p + 5] | data[p + 6] << 8
    mask = data[p + 8] | data[p + 9] << 8
    note = data[p + 13] | data[p + 14] << 8
    interval = data[p + 17] | data[p + 18] << 8
    if note != (data[p + 23] | data[p + 24] << 8):
        return -1, -1                   # the two paths must load one note
    if search_file(data, "FE %02X %02X" % (counter & 0xFF, counter >> 8)) <= -1:
        return -1, -1                   # nothing increments it: not a counter
    iv_off, mk_off = sid.to_offset(interval), sid.to_offset(mask)
    for off in (iv_off, mk_off):
        if not (0 <= off and off + VOICES <= len(data)):
            return -1, -1
    return iv_off, mk_off


# Effect bit $08, in the same block family and on the same counter as
# `wave_alternate` -- and the *note* rather than the waveform. Flash Gordon
# `$139A`, 24 bytes after bit $02's handler:
#
#     139A  LDA effect / AND #$08 / BEQ out
#     13A1  LDA counter,X / AND #$01 / BEQ alt   ; the per-voice frame counter,
#     13A8  LDA note,X                           ;   zeroed at note start
#     13AB  JMP fetch                            ; odd  -> the played note
#     13AE  alt: LDA alttbl,Y                    ; even -> a per-instrument one
#     13B1  fetch: ASL / TAY
#     13B3  LDA freqtbl,Y  / STA freqlo,X
#     13B9  LDA freqtbl+1,Y / STA freqhi,X
#
# So the voice's PITCH alternates every frame between the note the pattern
# played and a fixed note *number* held in a parallel per-instrument array,
# indexed by the same `i * instr_stride` every other effect table here is.
# All 80 records that set the bit also set bit $02, so what it sounds is the
# alternation's noise frame at a fixed pitch -- a click under the note.
#
# **Two operands are read and both are checked.** The alternate table's is
# what this returns; the frequency table's is checked against
# `sidfile.find_freq_table`, which locates the same table independently, and a
# disagreement means the index is being read against the wrong table -- which
# is what says the byte is a *note* rather than an arbitrary number. On the
# corpus the two agree on 21 of 21 files.
#
# **Not computed from a layout offset.** The table sits at
# `instr_base + instr_used * stride + 4` in 19 of the 22 files whose bytes
# match the shape, and W_A_R reads +29 and Saboteur II +20; the operand is the
# only thing right on all of them.
NOTE_ALT_SHAPE = ("{load} 29 08 F0 ?? BD ?? ?? 29 01 F0 ?? BD ?? ?? 4C ?? ?? "
                  "B9 ?? ?? 0A A8 B9 ?? ?? 9D ?? ?? B9 ?? ?? 9D ?? ??")


def _find_note_alternate(sid: SidFile, det: Detection) -> int:
    """File offset of bit $08's alternate-note table, or -1.

    Anchored on the player's own `LDA effect_byte` the way every other reader
    of `+7` is, which is what ties the block to *this* instrument table.
    Powerplay Hockey is the one corpus file whose bytes match the shape and
    which this declines: it carries two copies of the player (section 7.iiiii)
    and the block found is the other copy's, so its alternate table resolves
    to nonsense against the instrument table detection settled on. 22 files
    match the bare shape, 21 match it anchored, and the anchored set is the
    one where the operand means what this returns.

    **Bit $08 is the pulse-width accumulator in another dialect**
    (`pulse_lo_base`, Master of Magic `$C20F`, `ADC / STA $D402,Y`). The two
    populations are disjoint -- 21 files against 21, zero overlap -- so this
    is a second reading of the bit and not a missed case of the first, exactly
    as bit `$02` is the rise in Warhawk's dialect and the alternation here.
    """
    found = _effect_byte_address(sid, det)
    if not found or det.instr_start < 0:
        return -1
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    i = search_file(sid.data, NOTE_ALT_SHAPE.format(load=load))
    if i <= -1:
        return -1
    data = sid.data
    p = i + len(load.split())
    if p + 33 >= len(data):
        return -1
    alt = data[p + 18] | data[p + 19] << 8
    freq_lo = data[p + 23] | data[p + 24] << 8
    freq_hi = data[p + 29] | data[p + 30] << 8
    if freq_hi != freq_lo + 1:          # not the two halves of one entry
        return -1
    table = find_freq_table(sid)
    if table is None or table.addr != freq_lo:
        return -1                       # the index is not a note in that table
    instr_cpu = sid.to_address(det.instr_start)
    off = alt - instr_cpu + det.instr_start
    span = max(det.instr_used, 0) * det.instr_stride
    if not (0 <= off and off + span <= len(data)):
        return -1
    return off


# The orderlist reader, anchored on the one test every dialect makes: it loads
# a byte through a zero-page pointer and compares it with `$FF`.
#
#     C094  LDY index,X / LDA (ptr),Y / CMP #$FF / BEQ stop      (Rasputin)
#
# What it tests *next* is the dialect. Three corpus files -- Knucklebusters,
# Rasputin and Tarzan -- also compare `#$FD`, and for them that byte ends the
# voice's list rather than naming pattern 253. The other version-0 players
# never mention `$FD`, and reading it as a pattern is what let a voice run
# straight on into the next voice's data.
#
# **Anchored on the reader and not on the file**, because `CMP #$FD` occurs
# somewhere in plenty of players -- the window is the 48 bytes after the `$FF`
# test, which is where a dialect's other terminators live.
TRACK_READER = re.compile(rb"\xb1(.)\xc9\xff", re.DOTALL)
TRACK_FD_TEST = b"\xc9\xfd"
# Rasputin only: `$FE nn` is a two-byte command that *continues* the list --
# `CMP #$FE / BNE + / INC index,X / INY / LDA (ptr),Y / STA .. / STA ..`, the
# operand becoming a second gate's reload, i.e. a tempo change mid-orderlist.
# Everywhere else `$FE` ends the tune, which is what `legalise_restarts` is
# for; applying Rasputin's reading to all of version 0 rewrote 23 files and
# broke the byte-exact fixture.
TRACK_FE_COMMAND = re.compile(
    rb"\xc9\xfe\xd0(.)\xfe(..)\xc8\xb1(.)\x8d(..)\x8d(..)", re.DOTALL)


# Knucklebusters only: `$FD a b` is a three-byte command that CONTINUES the
# list, where Rasputin's `$FD` is `JSR` / `JMP` (this voice is done):
#
#     04B0  CMP #$FD / BNE pattern
#     04B4  INY / LDA (ptr),Y / STA $0980 / STA $0967     ; a: speed gate
#     04BD  INY / LDA (ptr),Y / STA $0468 / STA $0981     ; b: outer gate
#     04C6  INY / TYA / STA index,X / LDA (ptr),Y         ; then the pattern
#
# `$0980` is the speed gate's reload and `$0468` the operand of the `LDA #imm`
# the outer gate reloads itself from (self-modified), so the pair is a row length of
# `(a + 1) * (b + 1) / b` frames, changed mid-orderlist for every voice. Read
# as a terminator (the Rasputin reading), subtune 0's voice 2 stopped at its
# first `$FD` at frame 18042 and the other two voices never saw the tempo
# change that follows it: 2134 attacks against the original's 3417 at -t 600.
TRACK_FD_TEMPO = re.compile(
    rb"\xc9\xfd\xd0.\xc8\xb1(.)\x8d(..)\x8d..\xc8\xb1(.)\x8d..\x8d..\xc8\x98\x9d..\xb1(.)",
    re.DOTALL)


def _find_fd_tempo(sid: SidFile) -> int:
    """CPU address of `$FD a b`'s first-operand cell, or -1: see TRACK_FD_TEMPO.

    Anchored on the reader like `_find_track_terminators`: only a match inside
    the bytes after the orderlist reader's `$FF` test (the 48-byte window of
    `_find_track_terminators` plus the command's own length) counts, because
    the same bytes could in principle occur anywhere in a player.
    """
    for r in TRACK_READER.finditer(sid.data):
        m = TRACK_FD_TEMPO.search(sid.data, r.start(), r.start() + 48 + 28)
        # All three loads go through the one pointer the reader tested.
        if m and m.group(1) == m.group(3) == m.group(4):
            return m.group(2)[0] | m.group(2)[1] << 8
    return -1


def _find_track_terminators(sid: SidFile) -> tuple:
    """(does `$FD` end a list, is `$FE` a two-byte command) for this player."""
    fd = any(TRACK_FD_TEST in sid.data[m.start():m.start() + 48]
             for m in TRACK_READER.finditer(sid.data))
    return fd, bool(TRACK_FE_COMMAND.search(sid.data))


# The outer gate spelled with a CELL reload (`OUTER_GATE` wants an immediate):
#
#     C012  DEC $C53A / BPL work / LDA $C539 / STA $C53A / JMP exit  (Rasputin)
#
# Groups: the counter the DEC counts, the reload cell, the counter the STA
# writes back (the same cell, checked by the caller).
FE_OUTER_GATE = re.compile(rb"\xce(..)\x10.\xad(..)\x8d(..)\x4c", re.DOTALL)


def _find_fe_gate_restart(sid: SidFile) -> bool:
    """Does the `$FE nn` handler restart the gate its operand reloads?

    Rasputin's handler is `LDA (ptr),Y / STA $C539 / STA $C53A`: the operand
    goes into the outer gate's reload cell AND its counter. The counter is
    what decides when the next call is skipped, so every tempo change starts
    a fresh cycle -- R working calls, then the skip -- and the cycle the old
    value was part-way through is dropped, never run out. Read as a reload
    alone, each segment of the orderlist would carry a skip it does not have:
    `W / R` against the `(W - 1) // R` the player makes in a segment of `W`
    working calls (`goatwriter.restarted_gate_calls`).

    True only where the two cells the handler stores to are exactly the
    counter and the reload of one `FE_OUTER_GATE`, so a handler that writes
    the reload and some other cell reads False and keeps the plain ratio.
    """
    m = TRACK_FE_COMMAND.search(sid.data)
    if not m:
        return False
    stores = {m.group(4), m.group(5)}
    for g in FE_OUTER_GATE.finditer(sid.data):
        counter, reload, back = g.group(1), g.group(2), g.group(3)
        if counter == back and counter != reload and {counter, reload} == stores:
            return True
    return False


def _find_two_stage(sid: SidFile, det: Detection):
    """(found, attack_offset, duration_offset) for the two-stage waveform.

    Both offsets are into `sid.data` and are indexed by `i * instr_stride`,
    exactly like the instrument records themselves. Returns (False, -1, -1)
    unless the block is found *and* the note-start push chain independently
    puts the duration at attack+2.
    """
    found = _effect_byte_address(sid, det)
    if not found or det.instr_start < 0:
        return False, -1, -1
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    i = search_file(sid.data, TWO_STAGE_SHAPE.format(load=load))
    attack_at = 13
    if i <= -1:
        i = search_file(sid.data, TWO_STAGE_SHAPE_ZP.format(load=load))
        attack_at = 11
    if i <= -1:
        # The interleaved dialect's self-modifying exit. Last, so a file the
        # absolute or zero-page form already reads never reaches it.
        i = search_file(sid.data, TWO_STAGE_SHAPE_ILV.format(load=load))
        attack_at = 13
    if i <= -1:
        return False, -1, -1
    data = sid.data
    p = i + len(load.split())
    if p + 20 >= len(data):
        return False, -1, -1
    attack = data[p + attack_at] | data[p + attack_at + 1] << 8

    # **Every match, not the first.** The push chain is here to confirm the
    # block independently -- `duration == attack + 2` in 44 of 44 files -- and
    # taking only the first match turns that confirmation into a coincidence
    # of file order. Powerplay Hockey carries the player twice (section
    # 7.iiiii): the block above matches the engine that owns the patterns and
    # names `$4A09`, the first push chain is the *other* engine's and names
    # `$3C03`, and the pair disagreed for a reason that has nothing to do
    # with this file's two-stage attack. Its second push chain names `$4A0B`.
    #
    # The check itself is unchanged and still has to pass; what changes is
    # that a file may offer it more than one candidate.
    duration = -1
    for j in _search_all(data, TWO_STAGE_PUSH):
        if j + 16 >= len(data):
            continue
        cand = data[j + 15] | data[j + 16] << 8
        if cand == attack + 2:
            duration = cand
            break
    if duration < 0:
        # The push chain can be INTERRUPTED rather than absent (see
        # TWO_STAGE_PUSH_ANCHORED). Ask the narrower question directly: is
        # attack+2 the operand of a load that is then pushed? Formatted with
        # the expected address, so this confirms and cannot invent -- and it
        # is reached only where the chain found nothing, so no file the chain
        # already answers for can be re-decided here.
        want = attack + 2
        if search_file(data, TWO_STAGE_PUSH_ANCHORED.format(
                lo=want & 0xFF, hi=want >> 8)) > -1:
            duration = want
    if duration < 0:
        return False, -1, -1

    # Same inverse of SidFile.to_offset _effect_byte_address uses.
    instr_cpu = sid.to_address(det.instr_start)
    off = attack - instr_cpu + det.instr_start
    span = max(det.instr_used, 0) * det.instr_stride
    # Parenthesised: `not 0 <= off and ...` binds as `(not (0 <= off)) and
    # (...)`, which rejects only a negative offset that is also in range --
    # i.e. nothing -- and lets a table running off the end of the file
    # through. This is the guard on the offset the instrument bound is
    # computed from, so a bad one would be silently trusted.
    if not (0 <= off and off + span + 2 <= len(data)):
        return False, -1, -1
    # **The array this names can be the wave-program pointer array under
    # another reading, and that is not a misread.** Ricochet: this returns
    # $0ADF and `find_wave_program` names $0ADE -- one 8-byte row per record,
    # read by two routines under two effect bits. Bit $04's handler takes +1
    # as the attack waveform and +3 as its frames; bit $01's takes +0/+1 as a
    # pointer into the player. Which reading a record gets is that record's
    # own +7, and the file partitions exactly (measured at v0.5.480): the four
    # bit-$04 records carry $17/$81/$81/$81 at +1 and their pointer readings
    # land outside the player; the two bit-$01 records carry $994C/$9977,
    # both inside it and decoding to real programs, and their +1 reads as
    # $99 -- a byte the original never writes to $D404 (0 frames in 60 s)
    # and the conversion never emits, because goatwriter gates this array on
    # the record's own bit $04 (`arp_style & 0x04`), the second check
    # CLAUDE.md requires of every per-record effect bit. The $17 is the proof
    # the other way: 193 frames of it on the original's voice 3, one per
    # attack of record 0. `tests/test_two_stage.py` pins the partition and
    # the emission, so the earlier reading of this offset as "the pointer
    # high byte named as a waveform" is retracted here, where a grep for it
    # lands.
    return True, off, off + 2


def _bound_instruments(det: Detection, log: Logger):
    """End the instrument table where the two-stage array begins.

    The count comes from walking the records in `instr_stride` steps and
    stopping at the first +2 byte that is not a waveform. Nothing stops that
    walk at the end of the records: the array `_find_two_stage` just located
    follows them immediately, its rows are the same 8 bytes long, and its own
    +2 -- the low byte of the duration -- is a legal waveform often enough to
    keep the walk going. So it counts both tables and lands at roughly twice
    the truth: IK+ 30 where 15 are real, Wiz 40 where 20 are, Delta 44/22.

    The consequence is not cosmetic. Those phantom records are written out as
    instruments with an ADSR read from duration bytes, and a table of 58 trips
    the wavetable ceiling, so files were reported as losing real instruments
    to Goattracker's limit when they have half as many as counted.

    `two_stage_wave` is the array's +1, so the array -- and therefore the end
    of the records -- is one byte below it. Applied only when that lands on an
    exact multiple of the stride, i.e. when the two tables really are adjacent
    and equally sized; three corpus files (ACE II, Trans-Atlantic Balloon
    Challenge, W.A.R.) do not, and keep the count they had.

    Checked against what the music asks for rather than against the
    arithmetic. The bound adds no dangling reference that was not already
    there -- five files reference instruments they never contained at any
    count, from unreachable patterns full of bytes that were never note data,
    and the bound moves how many are unmet rather than which byte is at the
    top (`test_the_bound_adds_no_dangling_reference`). And over the 35
    stride-8 files carrying the array, 32 of which convert, in **five** the
    bound is exactly the highest record any pattern names: Auf Wiedersehen
    Monty, Kings of the Beach ingame, Lightforce, Nemesis the Warlock and
    Saboteur II. An accidental boundary does not land on the last instrument
    a tune plays, five times. (The note here used to claim the bound never
    falls below any reference, and to name Dragon's Lair II among the exact
    landings; the first overstated what the test pins, and the second no
    longer converts at all.)

    Mega Apocalypse, which v0.5.253's zero-page spelling adds to that
    population, was checked the same way before it was let in: 43 records
    counted, 21 before the array, and the highest instrument its patterns name
    is 18. (Its patterns also carry six rows naming instrument $43, which is
    beyond either count and was dangling before this too -- a bound is only
    answerable for the references that were resolvable without it.)

    **Only on the dialect it was validated on.** That paragraph is a
    measurement over the 34 *stride-8* files carrying the array, and v0.5.236
    made the two-stage block detectable in the stride-16 dialect too -- where
    the two bytes are inside the records (`+9` and `+11`) rather than in a
    table after them. **All nine of those files fail the multiple-of-stride
    test below and are untouched**, so the guard above is what the dialect
    rests on rather than the arithmetic.

    That sentence used to name Powerplay Hockey as the ninth file *passing*
    the test -- "the counter-example the rule promised could not exist", with
    a bound of 6 against the instrument 8 its patterns name, costing melody
    72% -> 66%. The counter-example was an artefact of reading the wrong copy
    of the player. That file carries the engine twice (section 7.iiiii), the
    block found for it was the cue engine's, and its two bytes sat in a table
    after the records the way the stride-8 dialect has them. Read from the
    engine its patterns belong to (section 7.jjjjj) they are inside record 0
    at `+9`/`+11` like the rest of the dialect, `span` is 8 against a stride
    of 16, and the test declines it. A reduction is still only meaningful on
    the population it was measured on -- but the file that appeared to
    disprove the boundary was measuring a table nobody plays.
    """
    if det.instr_stride != 8:
        return
    base = det.two_stage_wave - 1
    span = base - det.instr_start
    if span <= 0 or span % det.instr_stride:
        return
    bound = span // det.instr_stride
    if bound >= det.instr_used:
        return
    log(f"Instrument table ends at: ${base:X} (file offset) -- "
        f"{det.instr_used} counted, {bound} before the two-stage array")
    det.instr_used = bound

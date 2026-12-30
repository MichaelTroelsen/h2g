"""Wavetable entries, drum entries and the wavetable layout (split out of goatwriter.py, text moved unchanged)."""
from __future__ import annotations

import math
from collections import (Counter)
from fractions import Fraction
from typing import (List, Optional)

from ..detect import (Detection)
from ..sidfile import (SidFile)
from .constants import (DEFAULT_FORMAT, DRUM_ALT_FALL_STEP, DRUM_DEEPEN_MARGIN,
                        DRUM_MAX_SWEEP_STEPS, _drum_speed,
                        EFFECT_PITCH_SEQ_MASK, EFFECT_SFX_DRUM_MASK,
                        FIXED_ARP_PARITY_MASK, FORMAT_GTS5, NOISE_TICK_FRAMES,
                        RISE_SHIFT, SFX_DRUM_STAGED, SPEED_NOTE_RELATIVE,
                        WAVE_ENTRIES_PER_INSTR, WAVE_JUMP, WAVE_MAX_DELAY,
                        WAVE_NOISE_GATEOFF, WAVECMD_PORTADOWN, WAVECMD_PORTAUP)
from .instruments import (_table_length_byte)
from .primitives import (_arp_relative, _first_frame_lead, _gate_calls,
                         _note_freq, _rate_shift, _record_row_calls,
                         _wave_hold_byte)
from .arpeggio import (fixed_arp_duty_entries, gateoff_nibble_arp_budget_pair,
                       gateoff_nibble_arp_entries, _half_cycle,
                       nibble_arp_counter_gated, nibble_arp_counter_test,
                       nibble_arp_entries,
                       nibble_arp_first_half, nibble_arp_half_calls,
                       nibble_arp_half_cycle, nibble_arp_up, fixed_arp_up,
                       _nibble_gate_shape, unticked_arp_octave_entry,
                       GatePhase)
from .call_phase import nibble_gate_step_lead
from .gate_lattice import arp_halves, note_program, pass_grid, tick_on_grid
from .attack import (_counter_gate_restore_call, _fixed_attack_note,
                     fixed_attack_only,
                     _note_alternate_note, _two_stage_entries,
                     _two_stage_frames, _two_stage_pitch_seq_entries,
                     _voice_two_stage_entries, _wave_alternate_entries)
from ..cmd_chord import ChordArp
from .drums import (_arp_block, _chord_block, _arp_offsets, _sfx_drum_entries,
                    _sfx_drum_pitch_seq_entries)
from .notes import (_drum_steps_safe, _pitch_seq_entries, _pitch_seq_notes,
                    _pitch_seq_phase_notes, _pitch_seq_phased_entries)
from .wave_program import (_wave_program_entries)
from .note_pitch_split import NotePitch
from .sfx_tick_voice import stray_drum_record
from .stored_fall import stored_fall_offsets
from .wave_eor import (EOR_STOP_PROGRAM, EorPhase, eor_library,
                       has_skip_rows, wave_eor_block)
from . import constants as _gw_constants
from . import primitives as _gw_primitives
from . import tempo as _gw_tempo
from . import arpeggio as _gw_arpeggio
from . import lfo_wave as _gw_lfo_wave
from . import attack as _gw_attack
from . import rise_stair as _gw_rise_stair
def _wavetable_entries(sid: SidFile, det: Detection, i: int, effects: bool,
                       fmt: str, speed_table: List[tuple],
                       multiplier: int = 1,
                       min_notes: Optional[dict] = None,
                       lead: int = 1,
                       start: Optional[int] = None,
                       budget: int = WAVE_ENTRIES_PER_INSTR,
                       two_stage: bool = False,
                       sfx_drum: bool = False,
                       wave_program: bool = False,
                       pitch_seq: bool = False,
                       note_rows: Optional[dict] = None,
                       row_calls: int = 0,
                       no_test_restart: bool = False,
                       voice_two_stage: bool = False,
                       voice: Optional[int] = None,
                       gate_skip: Optional[int] = None,
                       arp_phase: Optional[int] = None,
                       arp_mask: Optional[tuple] = None,
                       arp_step_calls: Optional[int] = None,
                       hold_attack: bool = False,
                       pitch_phase: Optional[tuple] = None,
                       arp_tie_row: Optional[int] = None,
                       wave_alternate: bool = False,
                       log=None,
                       arp_gate_phase: Optional[int] = None,
                       hold_travel: bool = False,
                       pitches: Optional[dict] = None,
                       spans: Optional[dict] = None,
                       cut_out: Optional[list] = None,
                       keep_slide: bool = False,
                       stored_fall: bool = True,
                       sfx_stray: bool = False,
                       tie_late: bool = False,
                       play_groups: Optional[frozenset] = None,
                       longest_calls: Optional[int] = None) -> tuple:
    """The five (left, right) wavetable entries for instrument `i`.

    With `effects` false this reproduces the VB6 original exactly, fabricating
    a drum and an arpeggio from bits $01 and $04 of every instrument record in
    every file. With it on, each bit is read only where detection found the
    routine that reads it (det.effect_drum / det.effect_arp / det.effect_rise),
    because +7 is not a shared format: see detect._find_effect_routines and the
    census in H2G-CONVERSION-METHOD.md section 7. Corpus-wide that gate is the
    larger half of this function's error -- 159 of 450 records setting the drum
    bit and 544 of 683 setting the arpeggio bit are in a player with no such
    routine, and the original invents the effect for all of them.

    Where the drum routine *is* present the shape is also deepened; see
    _drum_entries.
    """
    data = sid.data
    base = det.instr_start + i * det.instr_stride
    arp_style = data[base + 7]
    wave = data[base + 2]

    # The fixed-interval dialect takes no interval from the record: its
    # routine adds a hardcoded octave (detect.arp_fixed_up), so the nibble
    # carries no information and the "zero nibble means no arpeggio" rule
    # below must not apply to it.
    # Gated on `effects` like every other read of the +7 byte: with the flag
    # off this function reproduces the VB6 original exactly, and the original
    # knew nothing of either dialect.
    arp_fixed = det.arp_fixed_up if effects else 0
    arp_note = arp_fixed or ((arp_style & 0xF0) >> 4)
    # The original substitutes $74 -- a +12 relative note, an octave-up
    # arpeggio -- whenever the high nibble is zero. The player does no such
    # thing: the nibble is written into the operand of the `SBC` at $13F4
    # ($13DB `STA $13F5`), so a nibble of zero subtracts zero and both halves
    # of the alternation play the same note. Half of every arpeggio instrument
    # in the corpus (315 of 660 records) has nibble zero, so the substitution
    # invents an octave arpeggio for all of them.
    drum = (arp_style & 1) == 1
    arp = (arp_style & 4) == 4
    tick = False
    # The nibble arpeggio block runs for every record that sets bit $04 and
    # writes $D400/$D401 from the note table on EVERY frame, a nibble of zero
    # included (it subtracts zero: Warhawk `$13F4 SBC #nibble`, `$140A STA
    # $D401,Y`). Under a drum it runs after the sweep and overwrites it, so the
    # sweep never reaches the chip. `arp` is cleared below for a zero nibble --
    # there is nothing to alternate -- but the overwrite is still there.
    arp_overwrites_sweep = False
    if effects:
        if not det.effect_drum:
            drum = False
        elif drum and note_rows is not None \
                and note_rows.get(i + 1 + lead) == 1:
            # **A record whose typical note is ONE row never runs the drum at
            # all -- not its sweep, not its noise tick, not its gate-off.**
            # The detected block (detect._find_effect_routines, Warhawk
            # $1366) opens on two guard loads, the second being the note's
            # remaining duration: Chimera `$C4DA LDA $C631,X / BEQ $C50A`,
            # Commando `$5306 LDA $54F2,X / BEQ $5336`. A one-row note is a
            # `wait` of 0 (`_build_raw_pattern`), so that counter is 0 on every
            # frame of it and the block writes nothing. Chimera's records 7/8
            # (`$BF00`/`$BF05`, effect `$05`) are played only in one-row
            # arpeggio chains: siddump of subtune 0 holds `$11` on every frame
            # of their notes (5618-5632 ...), where the drum shape sounded
            # `81` noise and closed the gate on the attack's fourth frame. The
            # median, as for the sweep's depth (`median_played_durations`).
            drum = False
        elif drum and (data[base + 4] >> 4) and not (
                det.drum_sustain_gate_off
                or (det.drum_gate_off and arp and det.effect_arp
                    and arp_note != 0)):
            # **`drum_sustain_gate_off` exempts every sustaining drum
            # record** (v0.5.615, per song). The player's drum
            # block closes the gate and falls the pitch whatever the sustain:
            # Crazy_Comets record 1 (`00 08 81 1A 69 00 00 01`, S=6) reads
            # `81` then `80` with freq-hi $13 -> $0E from each onset, where
            # the exemption held `81` gated and flat. Measured over the 28
            # drum_gate_off songs at f016698 (C:/t/gate-rest-encoding,
            # proto2.json): gate Crazy_Comets .869 -> 1.000, Spellbound .714
            # -> .924, Warhawk .860 -> .908; travel Crazy_Comets .81 -> .99;
            # melody/wave/adsr unchanged; aud within the noise floor. Heard
            # (user, 2026-10-25): Spellbound "right on", Warhawk "very good",
            # Crazy_Comets right only with `keep_hard_restart` -- its drum
            # releases on R=9 into the next note's attack and the SID's ADSR
            # delay swallowed the following beats (see _drum_tick_noise).
            # Not folded into drum_gate_off: across its 28 songs it would
            # also move Commando, Geoff_Capes, International_Karate,
            # Phantoms_of_the_Asteroid and Last_V8_C128_version (approved by
            # ear), none of them heard with it. On the shipped path
            # Last_V8_C128_version still emits its skydive (98 steps,
            # compact); only test_skydive_compact's fixture, which disables
            # goatwriter.dead_blocks, overflows 255 rows with it. The v0.5.164
            # verdict below stands where the option is off.
            #
            # **`drum_gate_off` exempted a record that also carries a live
            # arpeggio**, before that: its sweep is overwritten by the
            # arpeggio every frame (`arp_overwrites_sweep`'s reading), so the
            # gate-off is the whole of what the drum block leaves audible --
            # and the player closes the gate whatever the sustain. Commando
            # `$5306 LDA $54F2,X / BEQ` is the only guard on the note; the
            # noise branch writes `$5331 LDA #$80` and the rest `$5324 LDA
            # $54F8,X / AND #$FE`, both to $D404. Its record 1 (ADSR $064B,
            # effect $05) reads `41 80 80 40 40` from each onset in the
            # original, so it rings on R=$B from the attack peak; held, it
            # decays to S=$4 and the arpeggio is quieter than the original's.
            # A drum-only sustaining record keeps the rule below (v0.5.164's
            # listening verdict); the option does not reach it.
            # A record whose envelope sustains is not percussive, and the drum
            # shape is wrong for it in *both* its parts -- not just the pitch
            # sweep. Its second entry releases the gate, so a held tone drops
            # into its release on frame 2 and can never sustain at all. A
            # listener caught the sweep first ("out of tune") and then this,
            # once the sweep was gone ("still not correct"): the record was
            # still getting the drum's gate-off. Suppressing only half of the
            # treatment was the bug. See _drum_entries for the sustain rule.
            #
            # It owes the noise tick even so. The drum block's opening two
            # frames of noise are not part of the percussive treatment -- the
            # player writes them for any record carrying the bit -- and
            # dropping the whole block dropped those too, which is why
            # instrmap.py reports four of Commando's instruments opening on
            # noise in the original and on a pitched waveform here.
            drum = False
            tick = True
        arp_overwrites_sweep = (arp and det.effect_arp
                                and not det.arp_fixed_up and arp_note == 0)
        if not det.effect_arp or arp_note == 0:
            arp = False
        if drum and arp:
            # **A record setting both bits owes the noise tick as well.** The
            # drum block does not branch around the arpeggio: International
            # Karate $B15F is Warhawk $1366 byte for byte, and every one of its
            # exits -- the bit test, both guard loads and the `STA $D404,Y` at
            # the end -- lands on the `NOP` at $B19B, one byte before the
            # arpeggio's own `LDA effect / AND #$04` at $B19C. The two run in
            # sequence for such a record, the drum writing $D404 (noise while
            # the duration counter is still large) and the arpeggio then
            # overwriting the frequency it swept.
            #
            # Five slots cannot hold the drum's *sweep* beside the arpeggio's
            # pair, which is why the shape below keeps the arpeggio -- but the
            # tick is two entries and the variable-length wavetable has room
            # for them. `drum` stays true so the tail keeps its gate-off bit;
            # only the tick is added, by the same route a sustaining record
            # already takes.
            #
            # Measured on the original rather than argued from the bit: IK's
            # three both-bits records open `pul noi noi pul`, `saw noi noi saw`
            # and `pul noi noi pul` where we held the base waveform for all
            # four frames, and its missing noise frames (437 against 828) are
            # exactly this tick.
            tick = True
    if arp_note == 0:
        arp_note = 0x74
    # The direction, where the nibble block picks it per record (only
    # Formula_1_Simulator's opcode-spelled block does): None elsewhere.
    arp_up = (nibble_arp_up(sid, det, arp_note)
              if effects and not arp_fixed else None)

    # The LFO-table vibrato's per-frame program (`convert(lfo_wave=)`,
    # goatwriter.lfo_wave): the whole of a record with no effect bit of its
    # own, so nothing below it is lost. `det.lfo_wave_phases` names only
    # records `usable_phases` checked will fit; one that still does not
    # keeps the plain shape (and, having been skipped by the vibrato layout,
    # no vibrato).
    lfo_idx = det.lfo_wave_phases.get(i + lead + 1)
    if lfo_idx is not None and no_test_restart:
        lfo = _gw_lfo_wave.lfo_wave_entries(sid, det, i, lfo_idx, wave,
                                            speed_table, start, budget,
                                            multiplier)
        if lfo is not None:
            return lfo
        if log:
            log(f"LFO wave program........: record {i} does not fit its "
                f"{budget}-entry budget; it keeps the plain shape")

    # Bit $02's every-frame rise (`detect._find_frame_rise`): the record's
    # waveform for the frames that sound the note's own high byte, then one
    # portamento step looped for as long as the voice is on this program.
    if (effects and det.frame_rise and (arp_style & 0x07) == 0x02
            and fmt == FORMAT_GTS5 and start is not None):
        rise = _frame_rise_entries(wave, fmt, speed_table, multiplier,
                                   gate_skip, start, budget)
        if rise is not None:
            return rise

    # The byte-code wave program is the whole instrument where it applies: the
    # player's interpreter writes $D404 and $D401 itself and returns, so no
    # other shape in this function is reached for such a record.
    if wave_program and speed_table is not None:
        prog = _wave_program_entries(sid, det, i, speed_table, fmt,
                                     multiplier, budget,
                                     written=no_test_restart,
                                     hold_travel=hold_travel,
                                     pitches=pitches,
                                     spans=spans, row_calls=row_calls,
                                     start=start, cut_out=cut_out,
                                     keep_slide=keep_slide)
        if prog is not None:
            return prog

    # The bit-$80 drum, read before everything else because it is the whole
    # note: the player skips its own waveform and frequency writes on the frame
    # it fires (`BNE` past them), so nothing else in this function applies to
    # the instrument. Loops for as long as the note is held, as the player's
    # per-voice counter does.
    # `sfx_stray`: a record only voices other than the sfx voice play. The
    # player fires its hit on the sfx voice whichever voice runs the record, so
    # the hit written into this record's own program sounds on the wrong voice;
    # `sfx_tick_voice` spells it on the right one.
    if (sfx_drum and det.sfx_pitch >= 0 and (arp_style & 0x80)
            and fmt == FORMAT_GTS5 and not sfx_stray):
        # The $40 pitch fires once per *note* -- its counter runs out -- so it
        # goes in a prologue the loop's jump skips. Passed into a single looping
        # block it landed on every tick: exact on Trans-Atlantic, whose bursts
        # happen to line up, and 281 frames against the original's 35 on
        # Pandora. See H2G-CONVERSION-METHOD.md section 7.rrr.
        second = _fixed_attack_note(sid, det, i)
        # The attack waveform bit $04 holds after the hit, where the record
        # sets it; see `_sfx_drum_entries`.
        stage_wave, stage_frames = None, 0
        if (sfx_drum == SFX_DRUM_STAGED and det.effect_two_stage
                and (arp_style & 0x04) and det.two_stage_wave >= 0):
            at = det.two_stage_wave + i * det.instr_stride
            fr = det.two_stage_frames + i * det.instr_stride
            if max(at, fr) < len(data) and data[at]:
                stage_wave = data[at]
                stage_frames = _two_stage_frames(data[fr], arp_style)
        hit = _sfx_drum_entries(wave, det.sfx_pitch, det.sfx_period, multiplier,
                                second_note=second, stage_wave=stage_wave,
                                stage_frames=stage_frames)
        # A record setting bit $10 as well plays the arpeggio on the frames
        # the drum does not fire; only where the phase cell is carried
        # (`pitch_phase`) and the hit has no $40 prologue.
        if (hit is not None and pitch_seq and pitch_phase and second is None
                and (arp_style & EFFECT_PITCH_SEQ_MASK)):
            pnotes = _pitch_seq_phase_notes(sid, det, i)
            if pnotes is not None:
                both = _sfx_drum_pitch_seq_entries(
                    wave, det.sfx_pitch, det.sfx_period, pnotes, pitch_phase,
                    multiplier)
                if both is not None:
                    hit = both
        if hit is not None:
            left, right, loop = hit
            jump = len(left) + 1
            if start is not None and jump <= budget:
                # The jump targets the *loop*, not the block: a prologue before
                # it must not repeat. `loop` is 0 for the plain shape, which is
                # the whole block looping as before.
                return left + [0xFF], right + [start + loop]

    # Read before the drum and arpeggio shapes because in this dialect bit $04
    # is neither: `_find_two_stage` only reports a player whose $04 handler is
    # the attack-waveform block, and such a player sets neither effect_drum nor
    # effect_arp, so the two can never both apply to one record. Gated on
    # `effects` like every other reading of +7 -- with the flag off this
    # function still reproduces the VB6 original byte for byte.
    if (two_stage and det.effect_two_stage and (arp_style & 0x04)
            and det.two_stage_wave >= 0):
        at = det.two_stage_wave + i * det.instr_stride
        fr = det.two_stage_frames + i * det.instr_stride
        if max(at, fr) < len(data):
            frames = _two_stage_frames(data[fr], arp_style)
            # A record setting bit $10 as well gets **both**: in the player the
            # two are sequential tests on one effect byte, $04 choosing the
            # waveform and $10 the note, and neither can skip the other. Gated
            # per record on both bits -- `arp_style` is this record's own +7,
            # and `_pitch_seq_notes` re-checks $10 on it -- because a
            # file-level flag says only that the player reads the bit, which is
            # the mistake `_fixed_attack_note` made against Thundercats' drum.
            if (pitch_seq and fmt == FORMAT_GTS5 and start is not None
                    and (arp_style & EFFECT_PITCH_SEQ_MASK)):
                notes = _pitch_seq_notes(sid, det, i)
                if notes is not None:
                    both = _two_stage_pitch_seq_entries(
                        wave, data[at], frames, notes, start,
                        multiplier, budget, written=no_test_restart,
                        frames_per_step=det.pitch_seq.frames_per_step,
                        phases=pitch_phase,
                        phase_notes=(None if not pitch_phase else
                                     _pitch_seq_phase_notes(sid, det, i)))
                    if both is not None:
                        return both
                    if log:
                        log(f"Two-stage + pitch-seq.: record {i} "
                            f"(effect ${arp_style:02X}) does not fit its "
                            f"{budget}-entry budget; it keeps the attack "
                            f"waveform and LOSES its arpeggio")
            # Effect bit $40's fixed attack pitch, and the gate on it is bit
            # $80 rather than the bit itself.
            #
            # § 7.qqq measured the balloon song's three-bit drum -- $04, $80
            # and $40 interleaved by frame, the played note at offset 0, $80's
            # pitch at offset 1 and $40's at offset 2 -- and concluded that
            # `_fixed_attack_note` must never be passed here, because on that
            # record frame 1 belongs to $80 and melody falls 85% -> 39%. That
            # is a profile of a record carrying **all three** bits. Measured on
            # a `$44` record -- One_on_One's GT 2, 372 onsets, no distribution
            # at all on any offset:
            #
            #   offset 0   wf $43 (the record's own +2)   the PLAYED note
            #   offset 1   wf $81 (the attack)            $4310  <- fixed
            #   offset 2   wf $81                         $4310
            #   offset 3   wf $43                         $4310
            #   offset 4   wf $42 (gate off)              the next note
            #
            # With no $80 in the record nothing else claims frame 1, and the
            # fixed pitch starts there -- exactly where `_two_stage_entries`
            # puts it, since the frame-0 lead writes no note. So the gate is
            # the *drum* bit, per record: `arp_style` is this record's own +7,
            # the same per-record rule `_fixed_attack_note` itself applies to
            # $40 after Thundercats.
            #
            # **`VIBRATO.md`'s `atkpitch` bucket cannot move on this, and it
            # is not a defect in the emission.** That census names a row's
            # cause from the record's effect bits, so a `$44` record with no
            # other pitch-moving bit this player reads is filed under `$40`
            # whatever is actually moving its pitch -- and in the two rows
            # holding 543 of the bucket's 569 reversals it is something else
            # entirely. One_on_One's `$06A6` walks the pitch over offsets
            # 3-7 of every note (`$1920 $19e2 $1aa4`), and Knucklebusters'
            # `$0AAD` runs a plain 4-5 frame vibrato (`$0f14`..`$0ff0`, 22
            # reversals in one 84-frame note). Worse, `pitch_motion` skips
            # frames `a-1..a+1` and this effect is a *step to a constant*, so
            # even a perfect emission contributes ~0 reversals: wiring it
            # leaves the vibrato census on all nine affected files
            # byte-identical. What it does move is One_on_One's `slides`,
            # 4325 -> 4139 against the original's 2809, with every other
            # column on all nine files unchanged.
            #
            # The other four `atkpitch` rows -- Knucklebusters, Deep_Strike,
            # Sanxion and Food_Feud -- could not reach this code through
            # v0.5.486: all four have `det.wave_program < 0`, and that array
            # was where `_fixed_attack_note` read the note index. It now reads
            # the handler's own operand (`det.fixed_pitch_index`), which all
            # four carry; Food Feud's voice 3 went from 36 ties to 1351
            # against the original's 1396 on that change alone.
            # A counter vibrato gate keeps the fixed pitch to frame `gate`
            # (`_counter_gate_restore_call`); gated on `effects` like every
            # other read of the record's effect and vibrato bytes.
            two = _two_stage_entries(wave, data[at], frames, multiplier,
                                     attack_note=(
                                         None if arp_style & EFFECT_SFX_DRUM_MASK
                                         else _fixed_attack_note(sid, det, i)),
                                     budget=budget,
                                     written=no_test_restart,
                                     hold_attack=hold_attack,
                                     start=start,
                                     restore_call=(
                                         _counter_gate_restore_call(
                                             sid, det, i, multiplier,
                                             no_test_restart)
                                         if effects else None),
                                     longest_calls=longest_calls)
            if two is not None:
                return two

    # Effect bit $40 with no $04 beside it: the fixed attack pitch alone, on
    # the same counter. The record's waveform does not change, so the block is
    # `_two_stage_entries` with the record's own waveform as the "attack" --
    # the lead frame, `frames` frames at the fixed note, then the played note
    # back (or held to the vibrato gate, `restore_call`). Before this the
    # record fell through to the plain shape and never sounded the pitch
    # (`fixed_attack_only`; Lightforce 6, the one such record the corpus
    # plays). `frames` is the byte as it stands: no `$04` handler halves it.
    #
    # **Only a record some reachable pattern names.** `instr_used` is a count
    # of waveform-looking +2 bytes, and where the extension sits inside a
    # 16-byte record (Sun_Never_Shines) it runs past the table into data:
    # record 17 there reads `$40`, frames 128 and note index 0, and laying
    # 128 frames of fixed pitch out for a record no music plays cost 252
    # bytes of wavetable. `min_notes` omits an instrument no orderlist-
    # reachable pattern plays (`patterns.min_played_notes`), which is the
    # question here; None (a direct call) emits as the record says.
    if (two_stage and effects and det.effect_two_stage
            and (min_notes is None or (i + lead + 1) in min_notes)):
        only = fixed_attack_only(sid, det, i)
        if only is not None:
            held = _two_stage_entries(
                wave, wave, only[1], multiplier, attack_note=only[0],
                budget=budget, written=no_test_restart, start=start,
                hold_attack=hold_attack,
                restore_call=_counter_gate_restore_call(
                    sid, det, i, multiplier, no_test_restart))
            if held is not None:
                return held

    # The same attack with per-voice parameters (Ninja). Gated on `effects`
    # like every other reading of +7 -- with the flag off this function still
    # reproduces the VB6 original byte for byte, and the first version of this
    # block broke that. Gated too on the record's own bit $02 *and* on the
    # instrument having been resolved to a voice:
    # the player's tables are indexed by voice and a Goattracker wavetable is
    # per instrument, so an instrument played on two voices has two different
    # right answers and gets neither. `voice` is None for exactly that case --
    # see `tracks.instrument_voices` and `_record_voice`.
    if (voice_two_stage and effects and voice is not None
            and det.voice_two_stage_alt >= 0 and (arp_style & 0x02)):
        alt = data[det.voice_two_stage_alt + voice]
        threshold = data[det.voice_two_stage_frames + voice]
        pair = _voice_two_stage_entries(wave, alt, threshold, multiplier,
                                        budget=budget,
                                        written=no_test_restart,
                                        gate_skip=gate_skip)
        if pair is not None:
            return pair

    # Bit $04's arpeggio where its interval and counter mask are per voice
    # (Ninja $CB1E, `detect._find_voice_arp`), with bit $01's per-voice
    # waveform on the same counter where the record sets that bit too
    # (record 5, effect $05). Before the bit-$01 block below because a record
    # setting both needs both in one block, and it takes the outer gate's
    # skipped calls as part of the shape (`voice_arp_skip_phase`). A record
    # that also sets bit $02 is left to the blocks it had: its attack
    # waveform is not periodic, and no corpus record sets $02 beside $04.
    #
    # Bit $01 alone takes the same block with no interval where the outer
    # gate's phase is read: its alternation is on the same counter, so it
    # too holds across the skipped call (records 1 and 12 sounded
    # `41 81 41 81` where the player sounds `41 81 81 41 81 41 41 81`).
    # Both halves ride `convert(voice_arp=...)`, which clears the reading
    # when off: measured alone the bit-$01 half moves Ninja's `wave` .879 ->
    # .855 and `aud` .851 -> .843 (the harness aligns on the pitch, a frame
    # behind our gate), so it is not a default either.
    arp_here = arp_style & 0x04
    alt_here = (arp_style & 0x01) and det.voice_wave_alternate >= 0
    if (effects and det.voice_arp_interval >= 0 and (arp_here or alt_here)
            and not (arp_style & 0x02) and voice is not None):
        phase = _gw_arpeggio.voice_arp_skip_phase(sid, det)
        alt = data[det.voice_wave_alternate + voice] if alt_here else None
        if phase is not None and (alt is None or alt > WAVE_MAX_DELAY):
            pair = _gw_arpeggio.voice_arp_entries(
                wave,
                data[det.voice_arp_interval + voice] if arp_here else 0,
                data[det.voice_arp_mask + voice] if arp_here else 0,
                phase, multiplier, start, budget,
                written=no_test_restart, alt=alt)
            if pair is not None:
                return pair

    # Bit $01's alternating waveform where its table is per voice (Ninja).
    # Placed after the per-voice two-stage block because the player runs the
    # two in that order and the later write wins: bit $01's block is at
    # `$CADD` and bit $02's at `$CAFD`, both storing to `$D404`, so a record
    # setting both sounds $02's. No corpus record sets both.
    #
    # Gated on `effects`, on the record's own bit $01, and on the instrument
    # having been resolved to a voice -- `_record_voice`, the same rule the
    # block above uses, because the table is indexed by voice and a
    # Goattracker wavetable is not.
    if (effects and (arp_style & 0x01) and voice is not None
            and det.voice_wave_alternate >= 0):
        # `alt_first`: the branch runs the opposite way from W_A_R's dialect
        # (detect.VOICE_WAVE_ALT_SHAPE), so the note's second call sounds the
        # alternate rather than the record's own. Read off the branch and
        # measured on voice 1, whose onset frame is `41` and whose next frame
        # is `81`.
        pair = _wave_alternate_entries(
            wave, data[det.voice_wave_alternate + voice], multiplier, start,
            budget, written=no_test_restart, alt_first=True)
        if pair is not None:
            return pair

    # Effect bit $10's arpeggio, after the two-stage block because a record
    # setting both ($14 here) gets its waveform from that one -- and because a
    # record with no waveform of its own reaches this and is declined. That is
    # still an under-read: `_sfx_drum_entries` stopped making it in v0.5.253
    # by routing the held byte through `_wave_byte`, and the same encoding is
    # available here.
    if pitch_seq and fmt == FORMAT_GTS5:
        # The player's phase, where `pitch_seq_phases` could carry it for this
        # instrument; otherwise the modal rotation below, as before.
        if pitch_phase and start is not None and wave & 0xF0:
            phase_notes = _pitch_seq_phase_notes(sid, det, i)
            if phase_notes is not None:
                phased = _pitch_seq_phased_entries(phase_notes, pitch_phase,
                                                   wave, multiplier, start,
                                                   budget)
                if phased is not None:
                    return phased
        arpseq = _pitch_seq_entries(sid, det, i, wave, multiplier)
        if arpseq is not None:
            left, right = arpseq
            if start is not None and len(left) + 1 <= budget:
                return left + [0xFF], right + [start]

    # Effect bit $02's alternating waveform, after the two-stage block for the
    # reason the player gives: a record setting both gets its waveform from
    # $04's handler, which runs later and overwrites this one's cell on every
    # frame -- while its counter runs with the attack waveform, and afterwards
    # with the record's own `+2`. No corpus record sets both in any case.
    # Gated on `effects` like every other reading of +7, and on the routine
    # being present rather than on the bit alone: bit $02 is the *rise* in
    # Warhawk's dialect, and no file has both blocks.
    if effects and (arp_style & 0x02):
        alt_byte, alt_first = None, False
        own_note = None
        if det.wave_alternate >= 0:
            a = det.wave_alternate + i * det.instr_stride
            if a < len(data):
                alt_byte = data[a]
        # `det.wave_alternate_noise` -- the derived dialect (Hollywood or
        # Bust, Chicken Song; re-counted by a forced-on corpus byte-hash at
        # v0.5.494 + uncommitted tree, 1dde44a, it moves exactly those 2 of
        # 89 converting files) -- is emitted ONLY under the per-song
        # `wave_alternate` option, default off. The emission is the player's
        # own derivation, read off `detect.WAVE_ALT_NOISE_SHAPE`:
        # `AND #$07 / ORA #$80`, noise keeping the voice's control bits.
        elif wave_alternate and det.wave_alternate_noise:
            alt_byte = (wave & 0x07) | 0x80
            # **Frame 1's half is the counter's, and the counter is global.**
            # `_wave_alternate_entries` says the derived dialect sounds the
            # noise on frame 1 (`tri noi tri noi`), and this branch never
            # passed `alt_first`: the pair ran own/own/noise from the
            # attack. With the attack's parity walked
            # (`derived_arp_parities`) frame 1 is the noise where the attack
            # is even. Hollywood_or_Bust sub 2 record 9, aligned_firstwave:
            # the original reads `11/0C4E 81/1A13 11/0C4E` from each onset,
            # this branch read `11/0C4E 11/0C4E 81/1A13`. Only where the
            # wavetable owns the attack frame: see the nibble shape below.
            parity = det.derived_arp_parity.get(i + lead + 1)
            if parity is not None and not no_test_restart:
                alt_first = parity == 0
            # **Bit $04 rides the pair where its block reads the same
            # counter** (`det.wave_alternate_arp`, Hollywood or Bust $0792):
            # at mask $01 the note lowered by the nibble sounds on the
            # record's own waveform's frames and the note on the noise ones,
            # so the arpeggio is the own half's right byte. Returning the
            # alternation without it dropped the arpeggio outright (record 9,
            # `0C4E/11 1A13/81` in the original, `1A15` on every frame here).
            # A record on another mask (the octave's `$04`) alternates its
            # pitch over a longer cycle than the pair: it keeps the arpeggio
            # shapes below and goes without the noise, as before. No corpus
            # record reaches that case (`tests/test_wave_alt_arp.py`).
            if arp:
                per = det.arp_nibble_period
                if (det.wave_alternate_arp and per is not None
                        and per.half(arp_note) == 1):
                    own_note = _arp_relative(arp_fixed, arp_note, arp_up)
                else:
                    alt_byte = None
        # MEASURED AT 1dde44a + uncommitted tree, -t 180, under presets
        # (`fidelity.measure`, `_preset_opts`), option off -> on:
        #
        #   Chicken_Song      wave 88.3 -> 83.5%   noise 2556 -> 3780
        #                     (orig 4188)          melody 61.5 / seq 62.2 /
        #                     pitch 77.4 / onset 69.2% / attacks 2006 (orig
        #                     2000) / vib 0.30 -- all EXACTLY unmoved
        #   Hollywood_or_Bust melody 60.5 -> 49.0%  seq 58.8 -> 47.2%
        #                     pitch 85.2 -> 83.6%   wave 83.3 -> 72.2%
        #                     vib 0.27 -> 0.13      noise 0 -> 2998 (orig 4500)
        #                     nrun - -> 100%        attacks 3254 (orig 3255)
        #
        # Two populations, so one switch for the corpus is wrong either way:
        # unconditionally it ships Hollywood's -11.5pp of melody.
        # **SUPERSEDED at v0.5.589**: Hollywood's melody loss was record 9's
        # arpeggio, dropped by this branch, and `own_note` above carries it
        # now -- melody .774 -> .774 with the option, wave .833 -> .945
        # (presets.EXCLUDED_FROM_ALWAYS has the retaken figures). The earlier
        # table here (0aa0d5c, a 60 s window: Chicken_Song `wave 84.1 ->
        # 77.0%  noise 0 -> 545 (orig 654)`) is superseded, not contradicted --
        # the Chicken_Song baseline has since gained noise of its own.
        #
        # **The search does not adopt it on either file** (presets.py's
        # `wave_alternate` entry in EXCLUDED_FROM_ALWAYS has the run).
        # Chicken_Song's candidate moves the noise PITCH onto the original's
        # (ours 14148 -> 5614 against 5611), but the search's per-frame
        # `onset_frame_agreement` falls 0.808 -> 0.769 and `gave_back` vetoes
        # it; the report's per-instrument `onset` column does not move. So the
        # adoption is a hand-recorded, listening one.
        # H2G-CONVERSION-METHOD.md section 7.iiii still carries the 0aa0d5c
        # numbers -- outside this task's declared paths.
        if alt_byte is not None:
            # **Effect bit $08 rides the same pair.** It is the same counter
            # and the same phase test 24 bytes further on, alternating the
            # *note* where this block alternates the waveform, and all 80
            # corpus records that set it also set $02 -- so it is one shape
            # and not a second emitter. `_note_alternate_note` returns None
            # for a record that does not set the bit, which leaves every other
            # file's bytes exactly as they were.
            alt = _wave_alternate_entries(
                wave, alt_byte, multiplier, start, budget,
                written=no_test_restart, alt_first=alt_first,
                alt_note=_note_alternate_note(sid, det, i),
                sweep=_alt_drum_sweep(det, i, lead, fmt, speed_table,
                                      multiplier, row_calls, note_rows,
                                      min_notes, arp_style, drum and not arp),
                # The drum block's gate-off, where the record runs it
                # (`drum`, after the one-row rule above) or where only its
                # sustain rule cleared it (`tick`): the player masks the gate
                # whatever the sustain. The gate lasts the note's first frame
                # and the noise tick, the length `_drum_entries` holds.
                gate_frames=((det.drum_first_unit.get(i + 1 + lead)
                              or 1 + _noise_tick_frames(sid, det, play_groups))
                             if det.drum_gate_off and (drum or tick)
                             else None),
                own_note=own_note,
                # `drum_alt_sweep` is `drum_alt_fall` with no headroom held
                # back (`convert` has checked the table's room).
                sweep_headroom=(0 if det.drum_alt_sweep
                                else _gw_attack.ALT_FALL_HEADROOM),
                # Bit $01's stored-waveform fall beside the alternation
                # (`goatwriter.stored_fall`): Chicken Song record 3 only,
                # `det.stored_wave_fall` being the one corpus file's block.
                fall=(None if arp or not stored_fall else
                      stored_fall_offsets(
                          sid, det, i, arp_style, pitches,
                          (None if note_rows is None
                           or not note_rows.get(i + 1 + lead)
                           or row_calls <= 0
                           else note_rows[i + 1 + lead] * row_calls),
                          multiplier)))
            if alt is not None:
                return alt

    arp_set_keybit = 0 if drum else 1
    tail = (wave & 0xFE) | arp_set_keybit

    left = [wave, 0x00, tail, 0xFF, 0xFF]
    right = [0x00, 0x00, 0x00, 0x00, 0x00]

    # The tick goes at entries 1-2, not 0-1: the player writes the note's own
    # waveform on the note's first frame and the drum block's noise only from
    # the second. Traced on Commando's original, voice 0 reads
    # `15 80 80 14 14` from each onset -- own waveform, two frames of noise,
    # then the gate-off waveform. Putting the noise at entry 0 makes it two
    # frames early and drops that opening frame entirely.
    #
    # `off` is how far that pushes everything after it, so the arpeggio's and
    # the rise's jump targets still name the entry they mean. Variable-length
    # wavetables (v0.5.163) are what make the extra entries affordable.
    off = 0
    # A ticked fixed-interval record at -S1 whose phase is known: the octave
    # alternation is carried on the tick entries' right side as well as the
    # tails', so it starts on the original's frame rather than after the tick.
    phased = False
    if tick:
        # **DROPPING THIS GATE BIT IS REFUSED, and the reason is measured over
        # the population it reaches -- 33 of the 89 corpus songs at f0fd20c.**
        # Action Biker's drum opens THREE gated frames where its original opens
        # one (`09 | 81 81 81 80 ...` against `40 | 81 80 80 80 ...`), and
        # forcing these noise entries to a bare `$80` is the obvious repair.
        # A/B'd at -t 60 over all 33 reached files, it fails twice over:
        #
        #   * it does not fix the motivating defect. Action_Biker's
        #     `noise_run_agreement` stays 0.0, `noise_run_matched` 0 of 1 and
        #     `our_noise_frames` 682 against the original's 744 -- IDENTICAL in
        #     both arms. The run LENGTH is what is wrong there (62 runs of 11
        #     frames against the original's 12) and the leading gate bit is not
        #     what sets it.
        #   * and it costs melody on seven files, up to **-31.8pp**:
        #     One_Man_and_his_Droid 100.0 -> 68.2, Spellbound 95.4 -> 72.7,
        #     Phantoms_of_the_Asteroid 100.0 -> 92.9, Proteus 89.4 -> 81.8,
        #     Game_Killer 100.0 -> 97.4, Chimera 99.1 -> 98.5, Warhawk
        #     89.5 -> 89.3; Deep_Strike also loses a little `gate`.
        #
        # It DOES improve `gate` broadly (21 files better and nothing else
        # worse -- Commando 42.7 -> 57.6, Crazy_Comets 58.7 -> 77.4, Warhawk
        # 88.5 -> 95.3). **RETRACTED:** the claim quoted as "`nrun` and `wave`
        # move on NOT ONE of the 33" was measured at f0fd20c (v0.5.452), before
        # the gate-AND landed in 50a6178 (v0.5.483), when `noise_runs` could not
        # see the gate bit at all. Dropping the bit now moves `nrun` on Rasputin
        # (0/3 -> 3/3 in the rasputin-nrun-modal-1-vs-2 run record), so the
        # claim does not hold as stated. So the trade is a real gate gain
        # against a real melody loss, and this repo does not pay melody for
        # register agreement -- the same rule
        # `fidelity_better`'s note-keeping guard enforces.
        #
        # **THE OLD REASON FOR REFUSING IT WAS WRONG AND IS RETRACTED.** The
        # standing note (v0.5.445) said "ACE_II IS THE LEAD: its original wants
        # 0 leading gated frames, the change gives it 0, and it got WORSE -- so
        # the OR controls something beyond the leading count". ACE_II is **not
        # in the reach**: its conversion is byte-identical with and without this
        # bit, so the change gave it nothing and cannot have made it worse. Its
        # per-offset gate agreement against the original is identical to the
        # digit in both arms on all three voices. Whatever moved ACE_II in that
        # earlier A/B, it was not this expression -- so do not go looking for a
        # second thing the OR controls; on this evidence it controls the leading
        # gated frames and nothing else.
        noise = WAVE_NOISE_GATEOFF | (wave & 0x01)
        if det.drum_gate_off and drum:
            # **A held gate on a record whose sustain is 0 changes little the
            # ear can use, so the gate census's `short` kind overstates it**
            # (measured 2026-10-25, ab5fe67): with sustain 0 the voice decays
            # to silence gated or not. Forcing drum_gate_off on Lightforce
            # (AD $08 SR $08, drum + alternate-note record $03) moved `gate`
            # 56% -> 76% and left aud 94% and loud 98% where they were;
            # Tarzan's 1711 "ringing" voice-3 frames are a sustain-0 record
            # held through the original's 15-frame rest. Of the corpus' 39194
            # ringing `short` frames, 27312 sit on sustain > 0 (the audible
            # ones: Pacific_Coast, Proteus, Sanxion ...) and 11882 on sustain 0.
            # Do not adopt the option for the census alone.
            # **`drum_gate_off` takes the refused repair above per song**, for
            # a record that runs the drum (`drum`, the exempted sustaining
            # arpeggio included): the drum block writes its noise with the
            # gate clear -- Commando `$5331 LDA #$80 / STA $D404,Y` -- so the
            # gate lasts the note's first frame alone (Commando record 1:
            # `41 80 80 40`, Hunter_Patrol's `$0508` drum `81 80 80 80`).
            # `_drum_tick_noise`'s rule, the drum-only shape's: gate-off at
            # -S1, gated above it, where a gate-off tick would release the
            # voice before its attack has started.
            noise = _drum_tick_noise(wave, multiplier,
                                     written=no_test_restart)
        # **The tick's length is the player's speed gate less one, not the
        # constant**, exactly as it is in `_drum_entries` -- the same rule
        # about the same block, and this emitter had been reading it from a
        # hardcoded 2 while the other derived it. The corpus says which: the
        # five files whose noise runs regressed when the tick first reached a
        # both-bits record (Warhawk, Formula_1_Simulator, Spellbound, Proteus,
        # Last_V8) are exactly the five whose gate derives 1, and IK -- where
        # the original measures two frames of noise -- derives 2.
        extra = _noise_tick_frames(sid, det, play_groups) * max(1, multiplier) - 1
        tl, tr = [noise], [0x00]
        if extra == 1:
            tl.append(noise)
            tr.append(0x00)
        elif extra > 1:
            # A delay is current for value + 1 calls, and its right side is
            # read on the last of them, so $80 keeps it from moving the note.
            tl.append(min(extra - 1, WAVE_MAX_DELAY))
            tr.append(0x80)
        # **And the lead is a frame, not a call** -- `_first_frame_lead`, the
        # third emitter to need it and the third to have been written without
        # it. At `-S2` a single entry covers half of frame 0 and the noise
        # finishes the frame, so siddump (which samples at end of frame) reads
        # the tick where the player has the record's own waveform: Warhawk's
        # five ticked instruments all measured `noi pul pul pul` against the
        # original's `pul noi pul pul`, while its two drum-only ones -- which
        # take `_drum_entries`, where the lead was fixed in v0.5.220 -- matched.
        # `force=True` for the same reason that caller gives: this block has
        # always emitted entry 0, so gating it on `_first_frame_entry` would be
        # a second, unmeasured change.
        # (named apart from this function's `lead` parameter, which is the
        # instrument-number offset the wavetable pointers are built from)
        frame0, frame0_r = _first_frame_lead(wave, multiplier, force=True,
                                             written=no_test_restart)
        # **The tick is an addition, so it has to fit.** This block ignored
        # `budget` entirely: with the frame-0 lead two entries above -S1 and the
        # tick's own delay a third, it emits 7 or 8 where the caller has
        # reserved 5, and the layout's "nobody starves" guarantee is the
        # caller's arithmetic rather than a property the emitters held up. 122
        # of the corpus's records are in that case, and it only bites where a
        # table is nearly full: W_A_R at `--two-stage --pitch-seq` overran 255
        # by one and `gt2reloc` refused the file. Where there is no room the
        # record keeps the five-entry shape below -- the tick is what is lost,
        # not the table.
        # **The noise tick was holding the base note, and the original does
        # not.** The drum block writes $D404 and the octave block then writes
        # the frequency, every frame, tick included: Commando's original reads
        # `b U b U` from the frame after the attack on every octave onset
        # (`bUbUbUbUbUbU` x32 on voice 0), and this shape put the first octave
        # on entry 4, after both tick entries -- `0 0 0 0 1 0 1` against the
        # original's `0 1 0 1`, a swing that is wrong on EVERY frame of every
        # note. The phase is the note's attack-frame parity
        # (`fixed_arp_phases`); with it known, each tick entry is one frame --
        # a delay could not alternate -- and carries the octave where the
        # frame is odd. Only where the extra entries fit; otherwise the
        # unphased shape stands, as it does for every record the phase is not
        # known for. -S1 only: above it the tick is a delay of calls and the
        # shape is `ticked_arp_entries`', which carries the phase itself
        # (until v0.5.489 the loop below ran per call above -S1, SUMMARY
        # item 4 of the-seven-file-adc-0c-family).
        # `arp_phase` is the counter's residue on the attack frame since
        # v0.5.489 (`fixed_arp_phases`): for the parity mask, 0 puts the
        # first octave on offset 1 and 1 on offset 2. A duty mask never
        # reaches this shape -- `fixed_arp_duty_entries` below takes it.
        if (arp and arp_fixed and arp_phase is not None and multiplier == 1
                and (arp_mask is None or arp_mask[0] == FIXED_ARP_PARITY_MASK)
                and len(frame0) + extra + 5 <= budget):
            tl, tr = [noise] * (extra + 1), [0x00] * (extra + 1)
            phased = True
            arp_phase = 1 + (arp_phase & 1)
        tick = len(frame0) + len(tl) + 4 <= budget
    if tick:
        off = len(tl) + len(frame0) - 1
        # Two `tail` entries, mirroring the untimed shape's entries 1-2: the
        # arpeggio loops over the second of them and the entry after it, so
        # collapsing them to one puts the stop where the arpeggio's own
        # entries belong and the loop is never reached.
        left = frame0 + tl + [tail, tail, 0xFF, 0xFF]
        right = frame0_r + tr + [0x00, 0x00, 0x00, 0x00]
        if phased:
            # Entry k plays on frame k + 1 - len(frame0) after the attack
            # siddump names: with the lead, entry 0 is the record's waveform
            # on the frame the attack is read from (the test-bit frame before
            # it is silent to the trace); without it (`written`), the
            # instrument's firstwave owns frame 0 and entry 0 is frame 1. The
            # octave sits on every second frame from `arp_phase`, tails
            # included, and the two-entry loop keeps the parity.
            for k in range(len(frame0), len(frame0) + len(tl) + 2):
                if (k + 1 - len(frame0) - arp_phase) % 2 == 0:
                    right[k] = _arp_relative(arp_fixed, arp_note, arp_up)

    # A record that sets both bits gets both blocks in the player -- the drum
    # sets the waveform, the arpeggio then overwrites the frequency it swept
    # ($13F4 runs after $139F). Five entries cannot hold the drum's *sweep*
    # beside the arpeggio's pair, so such a record keeps the arpeggio and takes
    # the shape above: the record's waveform on frame 0, the noise tick, then
    # the gate-off tail the arpeggio alternates over. 62 of the 291 drum
    # records this gate keeps are in that case.
    if drum and effects and not arp:
        # min_played_notes is keyed by Goattracker instrument number, and this
        # function's `i` is the 0-based record index: instrument 1 is the
        # hardcoded Clear Voice, so record i is instrument i + 2.
        lowest = None if min_notes is None else min_notes.get(i + 1 + lead)
        typical = (None if note_rows is None
                   else note_rows.get(i + 1 + lead))
        # The tick length is the player's speed gate less one, not a constant:
        # `lengthleft` decrements once per duration unit, so the drum's "first
        # vbl" test stays true for `frames` frames and the note's own first
        # frame is spent by the init path. See `_noise_tick_frames`.
        #
        # Two attempts to measure this came back flat, and both were the
        # *metric*: an attack-anchored reading asks what the waveform is at
        # `a + k`, and that anchor moves when the run's length changes.
        # Measured position-independently (`fidelity.noise_run_agreement`) the
        # derived length takes the corpus from 19 of 74 drum instruments
        # matching the original's run to 43.
        # Under `arp_gate_lattice` the climb of a record that sets both bits is
        # the pattern side's, as a record's without the drum
        # (`rise_stair.rise_only_stair_records`), and its first step the
        # program's (`gate_lattice.first_rises`).
        climbs = (det.arp_gate_lattice and arp_style & 2
                  and i in _gw_rise_stair.rise_only_stair_records(sid, det))
        if climbs:
            det.rise_tie_records.add(i)
        return _drum_entries(wave, fmt, speed_table, multiplier, lowest,
                             # drum_sustain_gate_off: the player sweeps a
                             # sustaining drum too ($13 -> $0E, above)
                             sustain=(0 if det.drum_sustain_gate_off
                                      else data[base + 4] >> 4),
                             budget=budget,
                             tick_frames=_noise_tick_frames(sid, det, play_groups),
                             tick_more=(0 if no_test_restart else tick_on_grid(
                                 pass_grid(sid, det, multiplier, row_calls),
                                 multiplier,
                                 _noise_tick_frames(sid, det, play_groups))),
                             note_rows=typical, row_calls=row_calls,
                             written=no_test_restart, gate_skip=gate_skip,
                             sweep=not arp_overwrites_sweep and not climbs,
                             tick_ratio=getattr(
                                 det, "drum_tick_ratios", {}).get(i),
                             rise_calls=(_drum_rise_step_calls(
                                 multiplier, gate_skip,
                                 None if typical is None or not row_calls
                                 else typical * row_calls)
                                 if (_DRUM_RISE and not climbs
                                     and (arp_overwrites_sweep
                                          or _DRUM_SWEEP_RISE)
                                     and det.effect_rise
                                     and (arp_style & 2)) else None))

    if drum and not tick:
        if effects:
            # The arpeggio keeps entries 2-4, so all the drum can say here is
            # where it starts: the voice's own waveform, gate released. With
            # `effects` on a both-bits record no longer reaches this: it is
            # ticked above, and the tick block has already written entries
            # 1-2 and both tails. Only the `effects`-off shape -- which
            # reproduces the VB6 original and knows nothing of either
            # routine -- is left here.
            left[1] = (wave & 0xFE) or WAVE_NOISE_GATEOFF
        else:
            left[1] = 0x80 | arp_set_keybit
            right[1] = (0x80 - arp_note) & 0xFF
    elif not tick:
        # A ticked record already owns entry 1, and its tails sit at 3-4.
        left[1] = tail

    # The instrument's own entries are 1-based indices i*5+6 .. i*5+10, so its
    # third is i*5+8 -- the loop target for both the arpeggio and the rise.
    # The arpeggio and the rise both jump back to entries of their own block,
    # so the targets are this instrument's real start -- not arithmetic on its
    # index, which stops being true the moment any earlier record is longer
    # than WAVE_ENTRIES_PER_INSTR.
    base_entry = start if start is not None         else (lead + i) * WAVE_ENTRIES_PER_INSTR + 1
    first = base_entry & 0xFF
    second = (base_entry + 1 + off) & 0xFF
    third = (base_entry + 2 + off) & 0xFF

    if arp:
        # A fixed-interval block dividing its counter by a DUTY mask ($02,
        # $04, $07) is a square wave in frames, not the one-call alternation
        # every shape below emits; `fixed_arp_duty_entries` unrolls it from
        # the record's phase (0, the reset value, where no phase could be
        # walked). Gated on `effects` like every other read of the +7 byte,
        # and on the mask NOT being Commando's `$01`, whose files keep their
        # bytes exactly: the corpus byte-hash at v0.5.489 named the nine
        # mask != $01 files and nothing else.
        # **The counter steps once a call that passes the outer gate**, and
        # that call is (O + 1) / O of the original's frames where the player
        # has one (`_gate_calls`, the rule `_voice_two_stage_entries` already
        # obeys): Game_Killer's step is 10 of our calls at its -S9, not 9,
        # or the duty runs a call a step ahead of the rows it was walked
        # against. No other duty file has a `SongSpeeds.skip`, and at -S1
        # the rounding leaves the step one call.
        if (effects and arp_fixed and arp_mask is not None
                and arp_mask[0] != FIXED_ARP_PARITY_MASK):
            duty = fixed_arp_duty_entries(
                wave, tail, arp_mask[0], arp_mask[1],
                0 if arp_phase is None else arp_phase,
                _arp_relative(arp_fixed, arp_note, arp_up),
                # A `tempo_duty_split` clone's own step; the record's otherwise.
                (arp_step_calls if arp_step_calls is not None
                 else _gate_calls(multiplier, gate_skip)), base_entry,
                budget, written=no_test_restart,
                tick=((noise if det.drum_gate_off and drum
                       else WAVE_NOISE_GATEOFF | (wave & 0x01),
                       _noise_tick_frames(sid, det, play_groups)) if tick else None),
                # A record played under tie chains locks its octave to the
                # row (`fixed_arp_tie_rows`); never a clone's own step.
                tie_row=arp_tie_row if arp_step_calls is None else None)
            if duty is not None:
                return duty
        # $13CD: alternate between the note and the note minus the high
        # nibble, one frame each. Readme p.794: right side $60-$7F is a
        # negative relative note, so $80-N is -N semitones.
        hold = _wave_hold_byte(multiplier, wave)
        # **The nibble dialect's half is the RECORD's, not a frame**
        # (`detect.nibble_arp_period`): the block masks its counter with `#$02`
        # (`#$04` in Proteus and Formula_1_Simulator) where the nibble is an
        # octave and `#$01` otherwise, and the counter steps on calls that
        # pass the outer gate. Measured on the originals at 60 s: Warhawk's
        # `$090E`/`$080C` and International_Karate's `$0A08`/`$0F0B` alternate
        # in runs of 2 and 3 frames, their other records in 1s and 2s -- where
        # every shape here held a half for exactly one frame. None (the old
        # one-frame half) for the fixed dialect; Mozart's constant mask reads
        # as one counter step a half, 3 calls at -S2 behind its outer gate.
        arp_half = (nibble_arp_half_calls(sid, det, arp_note, multiplier,
                                          gate_skip)
                    if effects and not arp_fixed else None)
        # Where the gated half is not a whole number of calls the rounded
        # one is a rate error (`nibble_arp_half_cycle`): loop its halves.
        arp_cycle = (nibble_arp_half_cycle(sid, det, arp_note, multiplier,
                                           gate_skip)
                     if effects and not arp_fixed else None)
        if arp_cycle is not None:
            arp_half = arp_cycle
        # A ticked record above -S1 gets its own shape: the tick once, then
        # a two-frame loop of `m` calls a half (`ticked_arp_entries`). Until
        # v0.5.489 it fell to the per-call loop below, which toggled the
        # octave `m` times a frame -- measured at 312 samples a frame on the
        # packed Last_V8 (75 of 399 frames carrying both notes, split at
        # the half frame), invisible to siddump. The phase is applied only
        # under the parity mask, exactly as the -S1 tick shape gates it: a
        # duty record only reaches here when `fixed_arp_duty_entries`
        # declined its budget, and its residue is not a parity.
        # The nibble dialect's ticked record, its phase walked
        # (`nibble_arp_phases`): the alternation runs through the tick, as
        # the original's does (`ticked_nibble_arp_entries`). Above -S1 only,
        # as `ticked_arp_entries` is; a half of one frame is `multiplier`
        # calls where `nibble_arp_half_calls` reads None.
        per = det.arp_nibble_period
        test = (nibble_arp_counter_test(sid, per)
                if per is not None else None)
        # Where the outer gate's skipped frame lands on a fixed counter
        # residue, the original's own frame runs (`nibble_gate_runs`): the
        # long half on the half the original stretches, every boundary on a
        # frame. Both phased shapes below take them in place of the evenly
        # spread halves; None keeps those.
        gate_shape = (_nibble_gate_shape(sid, det, arp_note, multiplier,
                                         gate_skip, arp_gate_phase)
                      if effects and not arp_fixed and arp_phase is not None
                      else None)
        # Where they are not, the frame-0 lead is the attack's whole counter
        # step, `h = m (O + 1) / O` calls, not one frame: the next step -- the
        # first the block plays -- starts there (`nibble_gate_step_lead`).
        step_lead = (nibble_gate_step_lead(sid, det, multiplier, gate_skip,
                                           no_test_restart)
                     if gate_shape is None and effects and not arp_fixed
                     else 0)
        # `arp_gate_lattice`: every half on the player's passing calls,
        # counted from the fetch (`goatwriter.gate_lattice`).
        grid = (pass_grid(sid, det, multiplier, row_calls)
                if gate_shape is None and effects and not arp_fixed
                and not no_test_restart
                and arp_phase is not None and test is not None
                and nibble_arp_counter_gated(sid, per) else None)
        if grid is not None:
            g_mask = per.half(arp_note)
            g_up, g_steps = nibble_arp_first_half(arp_phase, g_mask, test[1])
            g_first, g_halves = arp_halves(grid, g_steps, g_mask)
            step_lead = grid.at(1) - max(1, multiplier)
        if (tick and effects and not arp_fixed and multiplier > 1
                and arp_phase is not None and test is not None):
            mask = per.half(arp_note)
            half = arp_half if arp_half is not None else multiplier
            first_up, steps = nibble_arp_first_half(arp_phase, mask, test[1])
            first_calls = max(1, round(steps * (sum(_half_cycle(half))
                                                / len(_half_cycle(half)))
                                       / mask))
            if gate_shape is not None:
                first_up, first_calls, half = gate_shape
            if grid is not None:
                first_calls, half = g_first, g_halves
            lead0, lead0_r = ((frame0, frame0_r) if not step_lead
                              else _first_frame_lead(
                                  wave, multiplier + step_lead, force=True,
                                  written=no_test_restart))
            # **The tick is `_noise_tick_frames` whole frames of calls, not
            # what one delay entry can hold.** `tl` is [noise, delay], and a
            # delay spends at most `WAVE_MAX_DELAY + 1` calls, so above -S9 the
            # sum read off `tl` (17 at -S10, where two frames are 20) cut the
            # tick short -- but this shape unrolls the tick into runs
            # (`_hold_run`), which have no such cap. International_Karate's
            # 17-call noise started at call 1 of a frame reaches one frame end
            # (call 9) and not the second (19): 112 of its 378 plain unit-3
            # notes read one noise frame where the original has two
            # (tests/test_ticked_nibble_tick_calls.py).
            tick_calls = (_noise_tick_frames(sid, det, play_groups)
                          * max(1, multiplier)
                          if _TICK_UNCAP_NIBBLE else
                          sum(1 if b > WAVE_MAX_DELAY else b + 1 for b in tl))
            if grid is not None:
                noise_frames = _noise_tick_frames(sid, det, play_groups)
                tick_calls = (noise_frames * multiplier
                              + tick_on_grid(grid, multiplier, noise_frames))
            shaped = _gw_arpeggio.ticked_nibble_arp_entries(
                lead0, lead0_r,
                tick_calls,
                noise, tail, _arp_relative(arp_fixed, arp_note, arp_up), half,
                first_up, first_calls,
                base_entry,
                budget,
                multiplier=multiplier, split=grid is not None)
            if shaped is not None:
                return shaped
        if tick and (hold is not None or arp_half is not None):
            shaped = _gw_arpeggio.ticked_arp_entries(
                frame0, frame0_r, tl, tr, noise, tail,
                _arp_relative(arp_fixed, arp_note, arp_up), multiplier, base_entry,
                budget,
                arp_phase=(arp_phase if arp_fixed and arp_phase is not None
                           and (arp_mask is None
                                or arp_mask[0] == FIXED_ARP_PARITY_MASK)
                           else None),
                half_calls=arp_half)
            if shaped is not None:
                return shaped
        # **The derived dialect's octave record runs on the attack frame, from
        # the counter's residue.** The block (`det.wave_alternate_arp`, mask
        # `$04` at an octave) reads the global counter on the note's own call,
        # so the call the attack sounds is the lowered note where
        # `fixed_arp_up(mask, branch, residue)` and the half runs on from
        # there (`derived_arp_residues`). The phased shape below takes
        # Commando's reading -- the init writes the note on call 0 and the
        # block starts on call 1 -- which is a call late here; and no
        # residue at all started every note on the raised half, wrong on
        # the half of Hollywood_or_Bust's record-4 attacks that sit on a
        # residue with bit 2 clear. Only where the wavetable owns the attack
        # frame, as the mask-$01 shape below.
        residue = (arp_phase if arp_phase is not None
                   else det.derived_arp_residue.get(i + lead + 1))
        if (effects and not arp_fixed and det.wave_alternate_arp
                and residue is not None and isinstance(arp_half, int)
                and not tick and tail == wave and not no_test_restart
                and multiplier == 1 and per is not None
                and test is not None and per.half(arp_note) > 1):
            mask = per.half(arp_note)
            first_up = fixed_arp_up(mask, test[1], residue)
            first_calls = 1
            while (first_calls < 2 * mask
                   and fixed_arp_up(mask, test[1], residue + first_calls)
                   == first_up):
                first_calls += 1
            shaped = nibble_arp_entries(
                wave, _arp_relative(arp_fixed, arp_note, arp_up), arp_half,
                base_entry, budget, phase=([], [], first_up, first_calls))
            if shaped is not None:
                return shaped
        if arp_half is not None and not tick and tail == wave:
            rel = _arp_relative(arp_fixed, arp_note, arp_up)
            # The walked residue places the first interval frame, as it does
            # for the ticked record above (`nibble_arp_first_half`); the run
            # is in counter steps, converted at the half's own call rate.
            # Where the attack's frame and that run make exactly one half on
            # the base note, the unphased shape already plays it, and keeps
            # its bytes. Over `budget` the unphased shape stands.
            if arp_phase is not None and test is not None:
                mask = per.half(arp_note)
                first_up, steps = nibble_arp_first_half(arp_phase, mask,
                                                        test[1])
                cyc = _half_cycle(arp_half)
                first_calls = max(1, round(steps * (sum(cyc) / len(cyc))
                                           / mask))
                halves = arp_half
                if gate_shape is not None:
                    first_up, first_calls, halves = gate_shape
                if grid is not None:
                    first_calls, halves = g_first, g_halves
                frame0, frame0_r = _first_frame_lead(
                    wave, multiplier + step_lead, force=True,
                    written=no_test_restart)
                lead_calls = (0 if no_test_restart
                              else max(1, multiplier) + step_lead)
                if not (isinstance(halves, int) and not first_up
                        and lead_calls + first_calls == halves):
                    shaped = nibble_arp_entries(
                        wave, rel, halves, base_entry, budget,
                        phase=(frame0, frame0_r, first_up, first_calls))
                    if shaped is not None:
                        return shaped
            shaped = nibble_arp_entries(wave, rel, arp_half, base_entry, budget)
            if shaped is not None:
                return shaped
        # The gate-off tail cannot loop through the attack, so it has its own
        # shape (`gateoff_nibble_arp_entries`); until then it fell to the
        # per-call loop below and toggled every play call above -S1.
        if arp_half is not None and not tick and tail != wave:
            shaped = gateoff_nibble_arp_entries(
                wave, tail, _arp_relative(arp_fixed, arp_note, arp_up),
                arp_half, base_entry, budget)
            if shaped is None:
                pair = gateoff_nibble_arp_budget_pair(arp_half)
                shaped = gateoff_nibble_arp_entries(
                    wave, tail, _arp_relative(arp_fixed, arp_note, arp_up),
                    pair, base_entry, budget)
                if shaped is not None and log:
                    cyc = _half_cycle(arp_half)
                    log(f"Gate-off nibble arpeggio: record {i} halves "
                        f"{cyc} do not fit its {budget}-entry budget; it "
                        f"alternates {pair} calls instead")
            if shaped is not None:
                return shaped
        # **The derived dialect's mask-$01 nibble runs on the attack frame.**
        # Every shape below takes Commando's reading -- the init path writes
        # the note on frame 0 and the block starts on frame 1 -- so the
        # unticked -S1 loop is `note note arp note arp`. Hollywood's block
        # (`det.wave_alternate_arp`) runs on the note's own frame from a
        # global counter (`derived_arp_parities`), so the lowered note is on
        # the attack where the counter is even: `0C4E 1A13 0C4E 1A13` on all
        # 375 record-9 onsets of sub 2, where this emitted `1A15 1A15 0C4F`.
        # Two entries from the attack, each frame's half by `fixed_arp_up`.
        # -S1 only, and only where the wavetable owns the attack frame
        # (`aligned_firstwave`, or the test-bit firstwave): under a written
        # one (`--no-test-restart`) the init call is a frame ahead of the
        # pitch, and the entries answer the original's frames one later by
        # the gate and on time by the pitch. Spelled there from the gate it
        # cost voice 1's melody .999 -> .749 at -t 180 under presets, the
        # stale init frame now naming each next attack from this note's
        # last half -- so the written firstwave keeps its bytes.
        parity = (det.derived_arp_parity.get(i + lead + 1)
                  if effects and det.wave_alternate_arp else None)
        if (parity is not None and not no_test_restart and not arp_fixed
                and not tick and not drum and multiplier == 1
                and tail == wave and per is not None and test is not None
                and per.half(arp_note) == 1 and budget >= 3):
            rel = _arp_relative(arp_fixed, arp_note, arp_up)
            notes = [rel if _gw_arpeggio.fixed_arp_up(1, test[1], parity + k)
                     else 0x00 for k in (0, 1)]
            return [wave, wave, WAVE_JUMP], notes + [first]
        if hold is None or tail != wave or tick:
            # -S1: a call is a frame, so the plain two-entry loop is already
            # at the player's rate. A ticked record lands here too: at -S1,
            # where a call is a frame; above it only where
            # `ticked_arp_entries` found no room, since the multiplier shape
            # below loops back to entry 0, which would replay the noise tick
            # once per arpeggio cycle.
            # The alternation belongs on the *third* call, not the fourth.
            # The player's own trace is `note note arp note arp ...` -- Commando
            # GT 2 reads `1D46 1D46 3A8C 1D46 3A8C` from each onset -- so the
            # arpeggio note goes on entry 2 and the jump returns to entry 1,
            # giving base, base, arp, base, arp. Carrying it on entry 3 with the
            # jump to entry 2 delayed the first swing by one call, and with the
            # `$09` first-frame waveform ahead of it the measured onset landed on
            # frame 3 or later where the player's is frame 1-2 -- 15 of the 24
            # corpus files with an arpeggio routine. The rate and the interval
            # were always right; only the phase was late.
            if effects:
                if not phased:
                    # **The unticked -S1 shape hard-coded offset 2 until
                    # v0.5.490.** Entry k plays on frame k after the attack
                    # (k + 1 where `written`: the firstwave owns frame 0, as
                    # the tick shape's empty lead reads it), and the loop
                    # over entries 1-2 keeps parity, so the octave goes on
                    # whichever of the two shares the parity of the first
                    # octave-up offset -- `1 + (residue & 1)`, exactly as the
                    # tick shape above and `ticked_arp_entries` read the
                    # residue. Parity mask only, the residue known, -S1 only
                    # (above it the loop is per call and the phase is the
                    # ticked shape's); everything else keeps entry 2. The
                    # corpus byte-hash at v0.5.490 moved exactly the
                    # residue-0 files: Geoff_Capes_Strongman_Challenge,
                    # Gremlins and Hunter_Patrol.
                    octave_entry = 2 + off
                    if (not tick and multiplier == 1 and arp_fixed
                            and arp_phase is not None
                            and (arp_mask is None
                                 or arp_mask[0] == FIXED_ARP_PARITY_MASK)):
                        octave_entry = unticked_arp_octave_entry(
                            arp_phase, written=no_test_restart)
                    right[octave_entry] = _arp_relative(arp_fixed, arp_note, arp_up)
                right[3 + off] = second
            else:
                # `effects` off means "reproduce the VB6 original", and the
                # fixture encodes its shape: the arpeggio on entry 3 with the
                # jump returning to entry 2. Correcting the phase here broke 26
                # byte-exactness tests -- the same leak, with the same count, as
                # `arp_fixed_up` before it was gated.
                left[3 + off] = tail
                right[3 + off] = _arp_relative(arp_fixed, arp_note, arp_up)
                right[4 + off] = third
        else:
            # At -S{m} each half must last m calls, which needs a hold entry
            # beside each -- five slots for attack + 2x(note, hold) + jump,
            # one too many. The jump target buys the slot back: it loops to
            # entry 0 rather than to `third`, so the attack entry doubles as
            # the first call of the note half. That is only sound because the
            # attack byte and `tail` differ at most in the gate bit and are
            # equal in all 45 corpus records reaching this branch -- re-entering
            # entry 0 rewrites the same waveform. `tail != wave` above keeps
            # anything else on the -S1 shape rather than emitting a retrigger
            # once per arpeggio cycle.
            #
            # A hold entry's right side is read on its final call
            # (gplay.c:705-717 falls through to the note code), so entry 3
            # carries $80 -- "no note change" -- or it would drag the
            # arpeggio note back to the base note one call early.
            left[1], right[1] = hold, 0x00
            left[2], right[2] = tail, _arp_relative(arp_fixed, arp_note, arp_up)
            left[3], right[3] = hold, 0x80
            right[4] = first
            # **The attack frame's residue places the first octave, here as in
            # `ticked_arp_entries`.** A parity-mask record whose attack
            # frame's counter reads odd gets its first octave on frame 2 (the
            # init call does not run the effect, so the next odd counter is
            # `a + 2`); the shape above raises on frame 1 whatever the
            # residue was, a frame early on every such note. Last_V8's
            # record 8 (AD $07, -S2): voice 0 raised on frames 1, 3, 5 on all
            # 149 of its arpeggiated notes where the original raises on 2, 4,
            # 6 -- PITCH_OCTAVE on 150 of 164 of the file's mismatched notes.
            # The cycle is the same, one frame (m calls) of base ahead of it:
            # the head, then the loop entered a frame later.
            if (effects and arp_fixed and arp_phase is not None
                    and (arp_mask is None
                         or arp_mask[0] == FIXED_ARP_PARITY_MASK)
                    and (arp_phase & 1) and not no_test_restart
                    and budget >= 7):
                left = [wave, hold, wave, hold, tail, hold, WAVE_JUMP]
                right = [0x00, 0x00, 0x00, 0x00,
                         _arp_relative(arp_fixed, arp_note, arp_up), 0x80,
                         third]
    # **EMITTER LIMIT: a record setting the rise AND the arpeggio loses the
    # rise.** This is an `elif` on the arpeggio, so such a record takes the
    # arpeggio shape above and no rise at all. The player runs both blocks
    # every frame, rise first (Warhawk $13A2 then $13CD, Spellbound $E2FF then
    # $E326), and the arpeggio reads the note index the rise has just
    # incremented -- so the pair CLIMBS together. test_effects.py's comment
    # "the arpeggio overwrites the frequency, so the arpeggio is what is
    # heard" is wrong about the original: it is the arpeggio of a moving note.
    #
    # MEASURED (raw per-frame semitones from each onset, subtune 0, 120 s;
    # original at -m1, ours under presets packed at -S5 and traced at -m5):
    # Spellbound record $11 (ADSR $AFFF, effect $56, the file's only record
    # setting bit $02), 5 notes of 281-282 frames on voice 1 in both arms.
    # NOT the only such record: the other four rise files carry rise+arp
    # records too, unmeasured here -- Kentilla's $11 is this one byte for
    # byte, Warhawk $17 is `$56` as well, Thrust $0A `$C6`, Bump_Set_Spike
    # $03 `$F7`. Original:
    #   +0 +0 -5 +0 -4 +1 -4 +1 -3 +2 +2 -3 +2 -2 +3 -2 +3 -1 +4 -1 +4 ...
    # -- the (0,-5) pair rising one semitone every 4 counter steps (~4.7
    # frames), +60 at its highest. Ours: `+0 +0 -5 +0 -5 +0 +0 -5 ...`,
    # +0 at its highest, on all 5 notes.
    #
    # Why not emitted: a wavetable note entry sets the frequency from the
    # PATTERN note plus its own relative byte (gplay.c:717-725, `note +=
    # cptr->note`) and skips the tick effects, so neither this branch's
    # PORTAUP nor a pattern portamento survives the arpeggio's next entry. The
    # stair can only be unrolled, one entry per counter step: 4 per semitone,
    # ~240 for the measured 60-semitone climb, against a song-wide table of
    # 255. A climb belongs on the pattern side (a legato note per semitone),
    # which this function cannot write.
    #
    # **The pattern side writes it now** (`rise_stair.py`, the last pattern
    # pass in `build_sng`): a note per semitone on `CMD_TONEPORTA` naming a
    # zero speed, which moves `mt_chnnote` and nothing else, so THIS
    # arpeggio program's next note entry plays the climbed note. This
    # branch still emits no rise for such a record; the program is the
    # arpeggio's either way. Measured on 82d60ac plus that change
    # (historical; subtune 0, 180 s, the arms above): all 5 notes climb +60
    # in 60 steps, every step within one frame of the original's, and the
    # per-frame climb level agrees on 1274 of 1406 frames (22 before).
    elif effects and det.effect_rise and (arp_style & 2) == 2:
        if i in _gw_rise_stair.rise_only_stair_records(sid, det):
            # **The climb goes on the pattern side as ties, so this program
            # does not glide as well** (`rise_stair`, the rise-only kind). A
            # glide here is what the trace prints as a `(+ xxxx)` bend on
            # every call where the original's step is a tie, Thrust `$04` and
            # `$13`: `bend` 2.56x. The pass reads this set to know the
            # record's glide is gone.
            det.rise_tie_records.add(i)
        else:
            index = _rise_speed_index(fmt, speed_table, multiplier)
            if index:
                left[2 + off] = WAVECMD_PORTAUP
                right[2 + off] = index
                right[3 + off] = third

    # The attack entry holds for one play call, which is one frame only at
    # -S1; under -S{m} it needs m. A delay entry ($01-$0F, held for N calls --
    # gcommon.h:56-57, gplay.c:698-704) buys those calls without spending a
    # waveform slot, and entry 1 is where it fits: in the plain and arpeggio
    # shapes entry 1 merely repeats entry 2's `tail`, and in the arpeggio's
    # case the loop runs over entries 2 and 3, so entry 1 is passed once.
    #
    # The rise shape is the exception -- its entry 2 is a command, so entry 1
    # is the only place the tail waveform is written, and the delay may take it
    # only where the tail *is* the attack byte and writing it changes nothing.
    hold = _wave_hold_byte(multiplier, wave)
    if hold is not None and not arp and not drum and not tick and (
            left[2] == tail or tail == wave):
        left[1] = hold

    # **The plain shape's third call is the next row's init call at three
    # calls a row, and it writes the pitch from the NEW note.** A note's own
    # init call runs no wavetable (gplay.c:403-405 `goto NEXTCHN`), so entry 0
    # plays on the call after it and entry 2 on the third, which at a 3-call
    # row is the next row's init call. A tie row (`CMD_TONEPORTA 00`) does
    # not skip the wavetable on that call and `cptr->note` is already its new
    # note, so entry 2's `+0` steps the pitch there -- a call before the
    # original's tie, which lands on its attack's offset (Gremlins: 69 of 69
    # voice-0 ties one tick after the attack, ours at +2 frames against the
    # original's +3). `$80` keeps the note on that call: the same waveform
    # byte is written, and the tie row's own command lands the pitch a call
    # later, exactly as it does where the program has stopped. Rows of any
    # other length put entry 2 off the boundary (or past the program).
    if (tie_late and row_calls == 3 and multiplier == 1 and not arp
            and not drum and not tick
            and left == [wave, tail, tail, 0xFF, 0xFF]
            and right == [0, 0, 0, 0, 0]):
        right[2] = 0x80

    return left, right


def _drum_tick_noise(wave: int, multiplier: int = 1,
                     written: bool = False) -> int:
    """The waveform byte of `_drum_entries`' noise tick.

    **The player writes it with the gate OFF**: `LDA #$80 / STA $D404,Y`
    (Warhawk $1397, Rasputin $C355), the constant `detect.DRUM_NOISE_IMMEDIATE`
    requires. Rasputin's original reads `$80` on all 660 noise frames that
    follow an attack of its four drum records (ADSR $0A0B/$0909/$0706/$0F0F,
    180 s under presets). We wrote `$81` on all 669 of ours.

    **Cleared at -S1 only.** A/B over the 33 files the change reaches, -t 180,
    presets, --sound. Measured at be0aeb1 (v0.5.510):

    * -S1, 11 files: `gate` up on 9 of them (Gerry_the_Germ 58.4 -> 65.2,
      Action_Biker 72.5 -> 80.7, Human_Race 60.3 -> 63.1). Action_Biker
      `nrun` 0.0 -> 1.0. `melody`, `seq` and attack counts did not move on
      any file. `aud` did not drop on any file. `loud` moved by -0.0008 at
      worst (Action_Biker).
    * above -S1, 22 files: `gate` and `nrun` gain as well (Rasputin `nrun`
      0.0 -> 0.67, `gate` 50.7 -> 56.7). But `loud` falls by 0.1pp or
      more on ten of the 22 files and rises on two:
      Formula_1_Simulator -2.4pp, Bump_Set_Spike -1.8, Warhawk -1.4,
      Proteus -1.4, Last_V8 -1.1, Rasputin -0.9. Kentilla (-S10) loses
      71 of its 271 voice-2 attacks, and `melody` drops 95.2 -> 90.7.
      Its frame 0 read the noise at that HEAD (`12 12 81 81 14`, with no
      lead frame), so clearing the gate left no frame where it reads set.
      **That does not reproduce at 0d18fce (v0.5.524)** (task
      `kentilla-s10-drum-lead-trim`, presets, -t 180, `--sound`): the lead is
      NOT trimmed on Kentilla -- its six drum records get budgets of 54 to
      123 against the 6 the full shape needs above -S1 -- and frame 0 reads
      the record's waveform (`12 15 81 81 14`). Gate cleared everywhere on
      Kentilla: 828 attacks and `melody` 0.9822 on both arms, `gate` 0.594
      -> 0.621, but `loud` 0.929 -> 0.922 (`aud` -0.04pp; `loud_ratio`
      1.092 -> 1.019). The gate-on span at -S10 is 343 lines, inside the 520
      of the ADSR delay below, so the loss of level is the same mechanism as
      at -S2. The lead is trimmed on exactly two corpus files, Chain_Reaction
      (-S3) and W_A_R (-S4), at the floor of 5 (`tests/
      test_drum_lead_budget.py`); neither loses a tick placement to it. What
      Kentilla still differs on is the gate bit and the outer gate's skipped
      call (`gate_skip` 10), 115 of 826 paired attacks. Not bisected: which
      commit between be0aeb1 and 0d18fce removed the old reading.
      Rasputin rendered with voice 2 solo for 60 s
      (sidplayfp): original 68.88 dB, gated tick 69.05, gate-off tick
      67.49. So the cleared gate costs 1.4 dB of the drum voice. This repo
      does not pay sound for register agreement.

    **Why only multispeed loses level: the SID's ADSR delay.** Read within
    the frame at 8586101 (v0.5.511): VICE's `dump` device, 312 lines a
    frame, 60 s under presets, with the drum voice swapped onto voice 3 so
    that ENV3 reports its real envelope. When the gate rises, the 15-bit
    envelope rate counter has to reach the attack period (9 cycles at
    A=0). Nothing has lowered the period beforehand (`no_hard_restart`, and
    the drum's ADSR is written one line before the rise), so the counter is
    above it and must run on through $7FFF and wrap first. The attack starts
    up to $8000 cycles = 520 lines (1.67 frames) after the rise. From the
    rise to the first ENV3 increase, median/max in lines: Rasputin 504/520,
    Formula_1_Simulator 513/521, Bump_Set_Spike 503/519, Gerry_the_Germ
    517/520.

    The gate is on for `m + 1` calls before the tick, 312 (m+1)/m lines.
    Measured: 624 at -S1 (Gerry_the_Germ, Action_Biker), 465-468 at -S2
    (Rasputin, Formula_1_Simulator), 373 at -S5 (Bump_Set_Spike). Only -S1
    outlasts the delay. Above -S1 a gate-off tick releases the voice before
    its attack has started. With the $80 tick, the attack starts inside the
    gate on 26 of Rasputin's 157 drum attacks (ENV3 peak mean 167, against
    255 with the gate kept). On Formula_1_Simulator it starts on 0 of 63
    gate-off ticks (peak 93), and on Bump_Set_Spike on 1 of 104 (peak 150).
    At -S1 it starts before the $80 tick on 15 of 15 (Gerry_the_Germ, peak
    255). A gated tick holds the gate through the delay, and every attack
    peaks at 255.

    The original never meets the delay. Its player writes ADSR $0000 before
    every gate rise (730 of 730 rises, all three voices), which drops the
    period to 9, so the wrap is done before the gate rises. Its attack
    starts within one line (156 of 156 drum attacks). ENV3 energy over the 4
    frames from each drum rise: original 78.31 dB, gated tick 77.40,
    gate-off tick 75.02. The gate-off tick with Goattracker's hard restart
    back on (no `no_hard_restart`) gives 77.41, but costs Rasputin `adsr`
    68.3 -> 63.8. So the gate stays on above -S1 until something lowers the
    period ahead of the drum. Holding the gate past 520 lines instead would
    move the tick a frame late. Probes: C:/t/rasputin-drum-noise-blip-one-
    frame-early/b4 (dump.py, dump2.py, attack.py, attack2.py).

    **The targeted hard restart does not lower it either** (A/B at v0.5.513
    plus the uncommitted cycle-3 merge, not shipped). The form tried: the
    hard restart back on for the drum records only (bit $01 in a drum
    player, above -S1), i.e. their gatetimer without bit $80. It reaches 29
    files. Goattracker writes `adparam` $0F00 on the fetch call, and its
    note init then writes the record's SR 1-2 lines BEFORE the gate rises.
    That raises the release period again while the gate is still off, so
    the counter is past the attack's 9 cycles when the gate rises. VICE,
    60 s, rise to first ENV3 increase, median:
    Formula_1_Simulator (window 620 lines) 513 -> 520,
    Warhawk (622) 515 -> 519, Proteus (621) 513 -> 519.
    The wrap survives a window longer than itself. Where the window is
    shorter, the rise inherits the rest of it: Rasputin's 309-line window
    gives 504 -> 209. The original's delay is 1 line.
    ENV3 energy over 4 frames, gated tick: Rasputin 77.40 -> 77.67 dB
    (original 78.31). It falls on the long windows: Formula_1 76.68 ->
    76.05, Warhawk 77.25 -> 76.47, Proteus 77.59 -> 76.47, Bump_Set_Spike
    77.76 -> 77.08. Under fidelity, -t 180, presets, --sound, 30 files:

    * Hard restart alone: `adsr` falls by 0.1pp or more on 11 files
      (Lightforce -4.5pp, Food_Feud -4.3, Deep_Strike -1.7, Bump_Set_Spike
      -0.9, Rasputin -0.6; mean -0.56pp, `adsr_exact` -0.96pp).
      `release_tail_agreement` falls on 17 files and rises on Rasputin
      (mean -9.1pp). `aud` mean is -0.25pp. No other column moves.
    * Hard restart with the gate-off tick: it wins back most of the `loud`
      the tick alone costs (Rasputin 95.5 -> 96.4, against 96.3 at HEAD;
      Formula_1 94.1 -> 96.1, HEAD 96.4). It carries the tick's `gate`
      (mean +1.6pp) and `nrun` (mean +11.7pp) gains. But it also carries
      the same `adsr` and `release_tail` losses, and Kentilla's `melody`
      95.2 -> 78.4, which is the tick's cost.

    Pinned by `tests/test_drum_hard_restart_window.py`. Probes:
    C:/t/drum-note-envelope-reset-above-s1/p.

    **Neither does release nibble 0 on the record, nor `gt2reloc -A0000`**
    (A/B at the bridged tree dbb9364 = v0.5.516's code, not shipped;
    `tests/test_drum_release_adparam.py`). Release 0 on the drum records
    (bit $01, drum player, -S>1; the same 29 files the hard restart
    reached) does remove the wrap: the share of drum attacks starting
    within 5 lines of the rise goes 0.019 -> 0.864 on Rasputin (0.88-0.91
    on Formula_1, Warhawk, Proteus, Bump_Set_Spike; median delay 514 -> 0,
    the original's is 1) and ENV3 energy over 4 frames rises (Rasputin
    76.42 -> 76.88 dB, original 78.31; Formula_1 76.68 -> 77.78). But the
    release is what the drum rings with after its gate-off tick, and R=0
    cuts it: ENV3 summed over 8 frames from the rise 501665 -> 278660 on
    Rasputin (original 531166), energy over 8 frames 80.44 -> 78.14 dB
    (original 80.71). Fidelity, -t 180, presets, --sound, 29 files:
    `adsr_exact` falls on 28 and rises on none (mean -24 pp),
    `release_tail_agreement` the same (mean -31 pp, Proteus 1.0 -> 0.31),
    `loud` -1 pp and `aud` -1.5 pp, `nrun` up on two files.

    **Release 0 at note init, restored by a wavetable `CMD_SETSR` on the
    call before the gate-off tick, keeps the tail and brings the wrap back**
    (task `drum-release-setsr-at-gate-off`, base 5813a45, not shipped;
    `tests/test_drum_release_setsr.py`). Built: the frame-0 padding entry
    (the waveform repeat, or the last call of the delay holding it) becomes
    `$F6 sr`, which gplay.c:650 writes to `$D406` in that call, so the noise
    tick keeps its call; +0 slots at -S2, +1 above. 19 of the 29 files moved.
    VICE, 60 s, rise to first ENV3 increase: the share starting within 5
    lines stays 0.5-4.9% (head 0-3.0%; release 0 whole-note 0.86-0.91), the
    median 466-512 lines. The 8-frame tail is kept (Rasputin 500981 -> 504367,
    release 0: 278660). Fidelity, -t 180, presets, --sound: `adsr_exact`
    mean -0.27 pp (down on 9, rises on none, Thrust -1.6 pp),
    `release_tail_agreement` unmoved. So the SR write at note init is not
    what lowers the period: it is the release the PREVIOUS note ran at. The
    release-0 arm removed the wrap because the whole previous release ran at
    period 9; restoring the release at the gate-off tick gives the long
    period back for the rest of that note, and a counter that has cycled at
    it is above the attack's 9 when the next gate rises. What removes the
    wrap is a window of period 9 of at least one wrap (~33 ms) before the
    rise, as the original's `ADSR $0000` write is, and that also cuts the
    previous tail; no write at the rise can.

    **That window, built, does lower the wrap on three files and still loses
    `adsr_exact` on all five** (task `open-a-window-of-period-9-before`, base
    ba696cb, not shipped; `tests/test_drum_window_setsr.py`). The restore
    above plus a second `$F6 00` after the tail behind a delay, timed
    `back` frames before the record's typical note end. Same 19 of 89 files
    move as with the restore alone. VICE, 60 s, share of attacks rising
    within 5 lines, head -> window (back 2): Rasputin 0.023 -> 0.659,
    Warhawk 0.025 -> 0.252, Proteus 0.007 -> 0.209, Formula_1 0.008 -> 0.016,
    Bump_Set_Spike 0.000 -> 0.014 (release 0 whole-note: 0.86-0.91). Tail
    sum8 -0.5 to -2.6 % on four, Rasputin +3.4 %. Fidelity, -t 180, presets,
    --sound, 29 files: `adsr_exact` down on 13, up on none, mean -0.9 pp
    (Thrust -5.4, Formula_1 -3.0, Kentilla -4.3); Rasputin
    `release_tail_agreement` 0.875 -> 0.75; Kentilla and Spellbound
    `melody`/`sequence` fall (1 -> 0.982 and 0.9985), cause not traced.
    On the five files back 0.5, 1, 2, 3, 4 frames all lower `adsr_exact` on
    every file. The original's `$0000` write is a window the converter
    cannot place per note: the wavetable knows the typical length, not
    this note's.
    `-A0000` (the original writes $0000 before every rise; Goattracker's
    `adparam` default is $0F00) changes no packed byte under presets on
    any of the 89 files that convert: every file carries `no_hard_restart`,
    greloc.c counts hard-restart instruments over USED instruments only and
    player.s assembles the `ADPARAM` store only when there is one. Forced
    to `no_hard_restart=False` on 14 files it lifts `adsr` (mean +8.5 pp;
    Warhawk 82.2 -> 96.8, Thrust 76.5 -> 95.4) and moves no other column,
    but the `.sng` does not store `adparam`: GoatTracker plays $0F00 where
    the harness would have measured $0000.

    `written` (`--no-test-restart`, or a `real_firstwave_instruments`
    record) keeps the gate. There the tick follows the firstwave call
    directly, with no lead between them, which is the layout the Commando
    GT 13 onset loss was measured on. No file in the A/B takes that path.
    """
    if multiplier <= 1 and not written:
        return WAVE_NOISE_GATEOFF
    return WAVE_NOISE_GATEOFF | (wave & 0x01)


def _drum_entries(wave: int, fmt: str, speed_table: List[tuple],
                  multiplier: int = 1, min_note: Optional[int] = None,
                  sustain: int = 0,
                  budget: int = WAVE_ENTRIES_PER_INSTR,
                  tick_frames: int = NOISE_TICK_FRAMES,
                  note_rows: Optional[int] = None,
                  row_calls: int = 0,
                  written: bool = False,
                  gate_skip: Optional[int] = None,
                  sweep: bool = True,
                  tick_ratio=None,
                  rise_calls: Optional[List[int]] = None,
                  tick_more: int = 0) -> tuple:
    """The five wavetable entries for a record whose player really has a drum.

    Warhawk `$1366`, read out of the 6502 rather than inferred from the bit:

        1366  LDA effect / AND #$01 / BEQ out
        136D  LDA $15B1,X / BEQ out       ; per-voice drum counter, still running?
        1372  LDA $1576,X / BEQ out       ; drum length, set?
        1377  LDA $1579,X / AND #$1F / SEC / SBC #$01 / CMP $1576,X
        1385  BCC $1397                   ; R still large -> EARLY in the note
        1387  LDA $15B1,X / DEC $15B1,X / STA $D401,Y  ; freq HI -= 1 per frame
        1390  LDA $157C,X / AND #$FE / BNE $139F       ; the voice's own waveform
        1397  LDA $15B1,X / STA $D401,Y / LDA #$80     ; ... or noise
        139F  STA $D404,Y

    So the drum is the voice's own waveform with the gate released and the
    frequency falling one high byte per frame -- and noise at the *start* (the
    BCC branch, taken while the remaining-duration counter is still large),
    or throughout, when the waveform masked to `& $FE` is zero.

    **The branch direction was recorded backwards until v0.5.90.** `A` is
    `W - 1` (the note's original duration less one) and `M` is the counter
    still counting down from `W`, so `BCC` -- taken on `A < M` -- fires while
    the counter is large, which is the beginning of the note, not its end. The
    sweep then runs for the rest of it: `W - 1` steps per note against the one
    this writes -- confirmed in VICE at v0.5.91, where Bump_Set_Spike's voice-2
    frequency-high shadow walks `0D 0C 0B 0A 09 08 07`, one per play call. The
    single step here is an under-render, and `bend` reports it as an overshoot
    only because siddump names the player's 256-unit steps as notes rather than
    bends. See H2G-CONVERSION-METHOD.md section 7.ii. H2G's version was a single noise tick *first* and then the waveform,
    with no sweep at all.

    Emitted here: attack, the gate-off waveform, the sweep, stop. The step size
    is literal (see _drum_speed, which divides the player's per-frame step by
    the -S multiplier); the depth is bounded by three things, and the block
    itself supplies two of them -- what cannot wrap (`_drum_max_steps`, its
    `LDA freqhi,X / BEQ out`), how long the note lasts
    (`_drum_duration_steps`, its `LDA remaining,X / BEQ out`), and what the
    wavetable can hold.

    **Why two and not `W - 1`.** A wavetable command entry executes exactly
    once and then `ptr[WTBL]` advances unconditionally (gplay.c:715-724): the
    delay branch is the `wave <= WAVELASTDELAY` *else* of the command branch,
    so a command cannot be held or repeated, and N steps means N entries. This
    layout gives each instrument exactly WAVE_ENTRIES_PER_INSTR of them
    (`wave_ptr = i * 5 + ...`), of which the drum shape needs an attack, a
    gate-off waveform and a stop -- leaving room for two. Depth past that is
    not a floor problem but a *layout* one, and lifting it means variable-length
    wavetables against a 255-entry budget: see H2G-CONVERSION-METHOD.md section
    7.oo.

    A step past the first is written only where `_drum_steps_safe` can prove it
    cannot wrap for any note the instrument is played at -- 184 of the corpus's
    192 drum instruments, across 40 files. The eight it declines are Last_V8's,
    whose unattributable rows reach Goattracker's lowest note. The `wave`
    metric cannot see any of this: it compares waveform class, and the class
    does not change while the frequency falls.

    All five entries are in use either way, so unlike the plain shape this one
    has no slot for a delay: its attack entry lasts one play call at every -S
    value, and only the sweep *rate* is scaled by the multiplier.

    **The noise ending is deliberately not written.** Emitting it as a fourth
    entry costs 2.4 points of corpus wave agreement (60.5% -> 58.1%) and takes
    noise frames from 5680 to 10666 against the original's 11641: in
    Goattracker a gated-off voice keeps its last waveform latched until the
    next note, so a noise entry at the end of the table stands for the whole
    rest of the note, while the player stops writing $D404 the moment its
    counter runs out. Measured on the corpus, not argued.

    A record that also sets the rise bit loses the rise here, except where the
    arpeggio's zero nibble overwrites the sweep (`rise_calls`): the climb
    then takes the slots the sweep would have. Kentilla $04 is the one such
    record in the corpus. A drum+rise record with no arpeggio and sustain 0
    (Kentilla $05) keeps its sweep and gets the rise laid round it
    (`_sweep_with_rise`: the sweep and the rise both write the frequency in
    the player); one that sustains (Thrust $13, sustain 15) is not swept by
    the rule below and still loses the rise. 5 files have the rise routine
    at all.
    """
    # The note opens on noise, for two frames, and then takes the voice's own
    # waveform. That is the `BCC` branch at Warhawk $1385 -> $1397: it fires
    # while the remaining-duration counter is still large, i.e. at the START of
    # the note, a direction section 7.ii corrected in v0.5.90 -- and the tick
    # is measurable, not inferred. Tracing Commando's original and taking the
    # length of the noise run at each onset splits cleanly in two: ADSR $0A09
    # holds noise for 11 frames (a real noise instrument), while five other
    # records hold it for exactly 2 and then switch to a pitched waveform --
    # 349 note onsets in that file alone. See instrmap.py.
    #
    # h2g removed this tick, on the stated grounds that "there is no such tick
    # in the player", judged by the corpus `wave` metric landing on a noise
    # frame about as often as noise occurs. The trace says otherwise, and the
    # VB6 original emitted it.
    # Entry 0 is the note's own waveform, and the tick follows it. The player
    # writes the waveform on the note's first frame and reaches the drum
    # block's noise only from the second -- Commando's original reads
    # `15 80 80 14 14` from each onset, visible in the siddump instrmap.py
    # publishes. Putting the noise at entry 0 (as this did) ran it two frames
    # early and dropped that opening frame.
    #
    # The noise's gate bit is `_drum_tick_noise`'s question: cleared at -S1,
    # as the player clears it, and kept above -S1, where clearing it was
    # measured to cost loudness (and, at an older HEAD, Kentilla's attacks --
    # no longer, see the docstring). Its docstring has the A/Bs. (It was kept everywhere because the noise used to be entry 0,
    # straight after the $09 firstwave: Commando GT 13 counted 0 onsets
    # against the original's 14 with $80, and 14 with $81. The lead below
    # now sits between them.)
    # **The waveform holds for a whole frame, which is `multiplier` calls.**
    # This entry was one call at every -S value until v0.5.220, so on a
    # multispeed file the noise below finished frame 0 and siddump -- which
    # samples at end of frame -- read the drum's tick where the player has the
    # record's waveform. It is the same defect v0.5.218 fixed in the other two
    # emitters, arriving by the other route: not the effect placed on frame 0,
    # but the waveform too short to keep it off. 20 of the 23 instruments still
    # reading a frame early after v0.5.218 were on `-S2` files, against 3 on the
    # 45 single-speed ones.
    # **The noise is emitted on the frame after the attack for every note, and
    # on an outer-gated player that is the right frame for three notes in
    # four, not all.** Warhawk $0F0A and Proteus $090A (reload 7, so one play
    # call in 8 is skipped at a fixed frame residue) traced at -m1 for 180 s:
    # the original's noise is the frame after the attack on 46/62 and 43/62
    # notes, a frame later on 8/62 and 9/62 (the skipped frame is the one
    # after the attack) and held a second frame on 8/62 and 10/62 (the skip
    # is the one after that). Which a note gets is `attack_frame mod 8` --
    # perfectly, in both files -- so it is the note's place in the song and not
    # its record, which one wavetable cannot say (the same finding as
    # Rasputin's, H2G-CONVERSION-METHOD.md 7.ooooooo). The majority frame is
    # what is written. tests/test_drum_wave_outer_gate_phase.py.
    lead, lead_r = _first_frame_lead(wave, multiplier, force=True,
                                     written=written)
    noise = _drum_tick_noise(wave, multiplier, written)
    left = lead + [noise]
    right = lead_r + [0x00]
    # Two frames is `2 * multiplier` calls, of which the entry above is one.
    # A delay entry is current for `value + 1` calls (see _wave_hold_byte), so
    # one more entry covers the rest at every -S value the corpus uses; its
    # right side is $80 because a delay's right side IS read, on its final
    # call, and anything else would drag the note.
    extra = tick_frames * max(1, multiplier) - 1
    if extra == 1:
        left.append(noise)
        right.append(0x00)
    elif extra > 1:
        left.append(min(extra - 1, WAVE_MAX_DELAY))
        right.append(0x80)
    # The call the outer gate skips in the tick (`tick_on_grid`), and with it
    # the split of the nibble arpeggio's tick (`ticked_nibble_arp_entries`):
    # the first frame keeps the gate, the rest is as shut as the player has it
    # (`LDA #$80 / STA $D404,Y`).
    head = max(1, multiplier)
    if (tick_more and head > 1 and extra + 1 - head > 0
            and len(lead) + 6 <= budget):
        keep = [noise] + _gw_arpeggio._hold_run(head - 1, noise)
        shut = extra + 1 - head + tick_more
        keep += [WAVE_NOISE_GATEOFF] + _gw_arpeggio._hold_run(
            shut - 1, WAVE_NOISE_GATEOFF)
        left = lead + keep
        right = lead_r + [0x00] + [0x80] * (len(keep) - 1)
    elif len(left) + 2 + tick_more <= budget:
        left += [WAVE_NOISE_GATEOFF] * tick_more
        right += [0x80] * tick_more
    left.append((wave & 0xFE) or WAVE_NOISE_GATEOFF)
    right.append(0x00)
    left.append(0xFF)
    right.append(0x00)
    # **And the base shape has to fit too.** Above `-S1` this is six entries --
    # the frame-0 lead is two and the tick's delay a third -- against the five
    # the caller reserves for every later record, on 75 corpus records. Only the
    # *sweep* below was ever checked. Where there is no room the multiplier
    # padding goes first: it is the smaller loss (the lead reverts to the one
    # call it was before v0.5.220) and it keeps the tick, which is the thing a
    # listener hears.
    while len(left) > budget and len(lead) > 1:
        del left[1], right[1]
        lead = lead[:-1]
    # Then the tick's own hold, which sits directly after the noise entry --
    # index `len(lead) + 1`, and only where the tick has one to give up. The
    # caller's floor is `WAVE_ENTRIES_PER_INSTR`, so trimming the lead alone
    # already fits every budget the layout hands out and this is the guard for
    # a caller that asks for less.
    if len(left) > budget and len(left) > len(lead) + 3:
        del left[len(lead) + 1], right[len(lead) + 1]
    while len(left) < WAVE_ENTRIES_PER_INSTR:
        left.append(0xFF)
        right.append(0x00)
    index = _drum_speed_index(fmt, speed_table, multiplier, gate_skip)
    # The sweep goes only on a record whose envelope actually decays. The
    # player's own gate is a single cross-voice cell written at note-start
    # (section 7.ii), which no per-instrument wavetable can encode, so *some*
    # approximation is forced -- and "every record carrying the bit" is a bad
    # one. A sustain of 0 falls to silence: a hit, where a downward sweep is
    # the whoop of a tom or a kick. A record that sustains is a held tone, and
    # sweeping it does not decorate the note, it detunes it for the note's
    # whole length and then holds the wrong pitch. Found by ear: a listener
    # picked out one sustaining record (Commando's, sustain 4) as "out of
    # tune", and suppressing its sweep as "much better". 60 of the corpus's
    # 284 drum-flagged records sustain; the other 224 keep the sweep.
    if index and not sustain and sweep:
        # `budget` is how many entries this record may occupy in total; the
        # caller shrinks it when the 255-entry table is running out. Below the
        # fixed five it changes nothing, so a file with room behaves as it did.
        held = _drum_duration_steps(note_rows, row_calls, multiplier,
                                    gate_skip, tick_ratio)
        # The corpus-wide cap (DRUM_MAX_SWEEP_STEPS) stands in for `held`;
        # where the record's own notes are measured, `held` is applied below
        # and the cap would only truncate a sweep the player really makes
        # (Zoids' record 12: 8 steps against the original's 12, held 17).
        # Only at -S1: `_drum_duration_steps` is checked against the original
        # there (Commando's 106 sweeps of exactly 5), while above it the
        # lifted sweep runs a step or two past the original's (Rasputin
        # voice 1: 12 against 11) and Formula_1_Simulator's 90 steps fill
        # its table, losing it tie blocks (melody 100% -> 98%).
        want = _drum_max_steps(min_note, multiplier, gate_skip,
                               capped=(tick_ratio is None
                                       and (held is None or multiplier > 1
                                            or not DRUM_SWEEP_UNCAP_S1)))
        prefix = left[:-1] if left[-1] == 0xFF else list(left)
        # strip the padding the tick block added, keeping the tick itself
        while len(prefix) > 1 and prefix[-1] == 0xFF:
            prefix.pop()
        pre_r = right[:len(prefix)]
        # The sweep's first frame changes nothing (`_drum_duration_steps`:
        # `LDA freqhi / DEC / STA` stores the value it loaded), so the
        # gate-off waveform entry before it must last that whole frame --
        # which is one call only at -S1. `_drum_sweep_hold` pads it.
        hold_l, hold_r = _drum_sweep_hold(prefix[-1], multiplier, gate_skip)
        room = max(0, budget - len(prefix) - len(hold_l) - 1)  # ... and the stop
        # No `max(1, ...)`: the tick's own four entries plus a stop already
        # fill WAVE_ENTRIES_PER_INSTR exactly, so forcing a step through would
        # push this record to six and, on a table close to full, past the
        # 255-row limit. A drum with no room loses its sweep, not its shape.
        steps = min(want, room) if want else min(
            room, 2 if _drum_steps_safe(2, min_note, multiplier) else 1)
        # ... and no deeper than a note of this record's own typical length
        # gives the player frames to sweep in. The pitch bound above says how
        # far a chain *may* fall; this says how far the original's own block
        # gets to before the note ends. Only ever a reduction of `want`, so
        # a record with no measured note at all is written exactly as it
        # was; one whose notes are long enough keeps the pitch bound, which
        # at -S1 is no longer cut at DRUM_MAX_SWEEP_STEPS (above).
        if held is not None:
            steps = min(steps, held)
        if not steps:
            hold_l, hold_r = [], []
        if rise_calls and steps:
            left, right = _sweep_with_rise(prefix, pre_r, hold_l, hold_r,
                                           steps, index, rise_calls, budget)
        else:
            left = prefix + hold_l + [WAVECMD_PORTADOWN] * steps + [0xFF]
            right = pre_r + hold_r + [index] * steps + [0x00]
        while len(left) < WAVE_ENTRIES_PER_INSTR:
            left.append(0xFF)
            right.append(0x00)
    elif rise_calls and not sweep:
        # **A drum record that also rises keeps the rise.** The player runs the
        # drum block and the rise block every frame; the zero-nibble arpeggio
        # after them writes the frequency from the note index the rise has
        # just raised (Kentilla $04, effect $07: `G-6 G#6 A-6 ... E-7`, one
        # semitone every fourth working frame, 9 steps in 38 frames, 50 notes
        # of voice 1, 1,021,013 units of voice-1 travel against our 99,408).
        # The drum's own sweep never reaches the chip (`sweep` is false), so
        # the slots it would use hold the climb, unrolled: a note entry
        # `+k` semitones from the pattern note per step, the gate-off waveform
        # held in between by delays. A glide (`CMD_PORTAUP` looped, the plain
        # rise's spelling) reads the right travel but siddump prints each of
        # its calls as a `(+ xxxx)` bend where the original's steps are ties:
        # `bend` read 0.96x -> 3.76x on the same file.
        prefix = left[:-1] if left[-1] == 0xFF else list(left)
        while len(prefix) > 1 and prefix[-1] == 0xFF:
            prefix.pop()
        gate_off = prefix[-1]
        prefix, pre_r, inside = _rise_inside(prefix, right[:len(prefix)],
                                             rise_calls, budget)
        cur = _calls_of(prefix)
        add_l: List[int] = []
        add_r: List[int] = []
        for k, at in enumerate(rise_calls[inside:], start=inside + 1):
            gap = max(0, at - cur)
            pend_l: List[int] = []
            pend_r: List[int] = []
            while gap > 0:
                run = min(gap, WAVE_MAX_DELAY + 1)
                if run == 1:
                    pend_l.append(gate_off)
                else:
                    pend_l.append(run - 1)
                pend_r.append(0x80)
                gap -= run
            pend_l.append(gate_off)
            pend_r.append(k)
            if len(prefix) + len(add_l) + len(pend_l) + 1 > budget:
                break
            add_l += pend_l
            add_r += pend_r
            cur = max(cur, at) + 1
        left = prefix + add_l + [0xFF]
        right = pre_r + add_r + [0x00]
        while len(left) < WAVE_ENTRIES_PER_INSTR:
            left.append(0xFF)
            right.append(0x00)
    return left, right


# The rise's cadence in the player's frames: the counter's step is one in four
# working frames, so one semitone every `4 * (O + 1) / O` frames under an outer
# gate of reload `O` (4.4 at Kentilla's 10). The first step's frame is measured
# on Kentilla $04 (-t 180, subtune 0, 48 voice-1 notes): the global counter's
# phase at the attack gives five step-frame patterns, 10/10/10/9/9 notes each.
# RETRACTED: this said a static program cannot follow them, and took each step's
# mode over the notes (`int(2.7 + 4.4 k)`: 2 7 11 15 20 24 29 33 37). The five
# are ONE program on the player's own clock: the notes start whole multiples of
# 4 working frames apart (24 rows of 3), so the counter always stands two
# working frames short of its step at the attack, and a working frame is
# `(O + 1) / O` frames. Steps at working frames 2, 6, 10, ... are 22 + 44 k
# calls at -S10, and an attack on call 0, 2, 4, 6 or 8 of its frame then reads
# the five patterns exactly (tests/test_drum_rise.py).
DRUM_RISE_FIRST_FRAME = 2
DRUM_RISE_STEP_FRAMES = 4

# Seam for tests/test_drum_rise.py: False restores the mode-per-step frames and
# the first step that waits for the noise tick to end.
_DRUM_RISE_WORKING_FRAMES = True

# Seam for tests/test_drum_rise.py: False restores the shape that drops the rise.
_DRUM_RISE = True

# Seam for tests/test_drum_sweep_rise.py: False restores the sweep that runs on
# past the rise and parks on the floor (a drum+rise record with no arpeggio).
_DRUM_SWEEP_RISE = True


def _calls_of(entries: List[int]) -> int:
    """Play calls a run of wavetable entries takes (a delay is value + 1)."""
    return sum((e + 1) if 0 < e <= WAVE_MAX_DELAY else 1 for e in entries)


def _rise_inside(prefix: List[int], pre_r: List[int], due: List[int],
                 budget: int) -> tuple:
    """(prefix, right, steps placed): the rise steps due before the drum's
    noise tick has ended, written inside it.

    The player's rise block runs on the noise frames too: Kentilla's first
    step shows on the noise's second frame (`684C/80` then `6E84/80`). A delay
    entry's right side is read on its last call, so the delay covering the step
    is cut there and carries the note; the entries after it that re-write the
    pitch write the raised one.
    """
    left, right = list(prefix), list(pre_r)
    placed = 0
    if not _DRUM_RISE_WORKING_FRAMES:
        return left, right, placed
    for at in due:
        start = 0
        for i, e in enumerate(left):
            last = start + _calls_of([e]) - 1
            if at <= last:
                break
            start = last + 1
        else:
            break
        if at < last:
            if len(left) + 2 > budget:
                break
            left[i:i + 1] = [at - start, last - at - 1]
            right[i:i + 1] = [0x80, right[i]]
            for j in (i, i + 1):
                if not left[j]:
                    # one call is no delay: repeat the waveform instead
                    left[j] = next(w for w in reversed(left[:i])
                                   if w > WAVE_MAX_DELAY)
        placed += 1
        right[i] = placed
        right[i + 1:] = [r if r == 0x80 else placed for r in right[i + 1:]]
    return left, right, placed


def _sweep_with_rise(prefix: List[int], pre_r: List[int],
                     hold_l: List[int], hold_r: List[int], steps: int,
                     index: int, rise_calls: List[int],
                     budget: int) -> tuple:
    """Drum sweep and rise on one record: the player runs both blocks.

    Kentilla $05 (effect $03), read off the player at `$AE3D`-`$AE99`: the
    drum block counts the frequency's high byte (`$AFE1,X`) down one a
    frame while it is non-zero and writes it, and the rise block, in the
    same frame and after it, raises the note index every fourth working
    frame and writes the whole frequency from the table. So the sweep is
    laid on the note the rise has reached (`03A9 03E0 03E0 02E0 01E0` is
    note, note + 1, then the high byte falling) and stops where the byte
    reaches zero; the next rise step writes the frequency back
    (`... 041B`). Without it the sweep ran on to the floor and the voice
    sat at `$0028` for the rest of the note.

    The first step goes inside the noise tick, on its own call
    (`_rise_inside`; where the tick has no room, or ends first, before the
    sweep, taking its one call out of the hold); the sweep
    then runs until the second step, and the later steps follow as
    `_drum_entries` lays the climb of the arpeggio's record.
    """
    gate_off = prefix[-1]
    due = list(rise_calls)
    left, right, k = _rise_inside(prefix, pre_r, due, budget)
    hl, hr = list(hold_l), list(hold_r)
    cur = _calls_of(left)
    if not k and due and due[0] <= cur + _calls_of(hl):
        left.append(gate_off)
        right.append(1)
        k = 1
        cur += 1
        if hl and 0 < hl[0] <= WAVE_MAX_DELAY and hl[0] >= 2:
            hl[0] -= 1
        elif hl:
            hl, hr = [], []
    left += hl
    right += hr
    cur += _calls_of(hl)
    nxt = due[k] if k < len(due) else None
    n = steps if nxt is None else min(steps, max(0, nxt - cur))
    # the entries the later steps need are counted first: the sweep gives
    # way before a step is dropped
    tail_l: List[int] = []
    tail_r: List[int] = []
    pos = cur + n
    for j in range(k, len(due)):
        at = due[j]
        gap = max(0, at - pos)
        pl: List[int] = []
        pr: List[int] = []
        while gap > 0:
            run = min(gap, WAVE_MAX_DELAY + 1)
            pl.append(gate_off if run == 1 else run - 1)
            pr.append(0x80)
            gap -= run
        pl.append(gate_off)
        pr.append(j + 1)
        if (len(left) + n + len(tail_l) + len(pl) + 1) > budget:
            break
        tail_l += pl
        tail_r += pr
        pos = max(pos, at) + 1
    n = max(0, min(n, budget - len(left) - len(tail_l) - 1))
    left += [WAVECMD_PORTADOWN] * n + tail_l + [0xFF]
    right += [index] * n + tail_r + [0x00]
    return left, right

# Seam for tests/test_ticked_nibble_tick_calls.py: False restores the tick length
# read off the single delay entry (17 calls at -S10, where two frames are 20).
_TICK_UNCAP_NIBBLE = True


def _drum_rise_step_calls(multiplier: int, gate_skip: Optional[int],
                          note_calls: Optional[int]) -> Optional[List[int]]:
    """Call offsets (from the note's first call) of each rise step.

    Step `k` (0-based) lands `first + step * k` WORKING frames after the
    attack, each `multiplier * (O + 1) / O` calls under an outer gate of reload
    `O`. Stops once a step would fall at or past the end of the note's typical
    length `note_calls`; None where that length is unknown.
    """
    if not note_calls:
        return None
    m = max(1, multiplier)
    working = (gate_skip + 1) / gate_skip if gate_skip else 1.0
    step = DRUM_RISE_STEP_FRAMES * working
    out: List[int] = []
    k = 0
    while True:
        at = (round(m * (DRUM_RISE_FIRST_FRAME * working + step * k))
              if _DRUM_RISE_WORKING_FRAMES else m * int(2.7 + step * k))
        if at >= note_calls:
            break
        out.append(at)
        k += 1
    return out or None


def _drum_sweep_hold(tail: int, multiplier: int = 1,
                     gate_skip: Optional[int] = None) -> tuple:
    """(left, right) entries holding the drum's gate-off waveform for a frame.

    The entry that writes it is one call; the player's frame is
    `_gate_calls(multiplier, gate_skip)` of ours. Until this, the first
    `CMD_PORTADOWN` ran on the very next call, so at `-S7` the sweep began
    six sevenths of a frame early. Measured on Warhawk `$0F0A` and Proteus
    `$090A` (O 7, `-S7`, 120 s, first frame below the attack's frequency):
    the original's first decrement lands on frame 3 or 4 (22/18 and 24/18
    notes -- 4 where the outer gate's skipped frame falls in the note's
    opening), ours on frame 2 (28 and 30 notes of 40 and 41).

    Spelt as `_first_frame_lead` spells its own frame: one repeat of the
    waveform for a single extra call, otherwise a delay, which is current for
    `value + 1` calls and whose right side is read on its last call -- hence
    `$80`. Empty at one call a frame -- and an outer gate of reload 3 or
    more rounds to one at `-S1` -- so no `-S1` file's drum moves: the corpus
    byte-hash under presets moved 17 files on this alone, every one packed
    at `-S2` or above.
    """
    rest = _gate_calls(max(1, multiplier), gate_skip) - 1
    if rest <= 0:
        return [], []
    if rest == 1:
        return [tail], [0x00]
    return [min(rest - 1, WAVE_MAX_DELAY)], [0x80]


def _drum_duration_steps(note_rows: Optional[int], row_calls: int,
                         multiplier: int = 1,
                         gate_skip: Optional[int] = None,
                         tick_ratio=None) -> Optional[int]:
    """Sweep steps a note of `note_rows` rows leaves the player room for.

    Read off the block in `_drum_entries`, in the units its two guards count
    in. `R` is the note's remaining length and it decrements once per duration
    *unit*, not per frame (`_noise_tick_frames`), so with `W = R`'s reload
    value the block spends:

    * `R == W`, one whole unit, on the `BCC` noise branch -- which writes the
      frequency without decrementing it, and is why the sweep begins at the
      unit boundary rather than at the note's first frame;
    * `R` from `W - 1` down to `1`, `W - 1` units, sweeping once per frame;
    * `R == 0`, the last unit, back out through `LDA remaining,X / BEQ out`
      with the frequency frozen where the sweep left it.

    A converted row is one unit and an event lasts `wait + 1` of them
    (`_build_raw_pattern`), so `note_rows` rows is `W + 1` and the sweep
    runs `(note_rows - 2) * frames_per_row` frames. The first of those
    frames writes the frequency it was already at -- `LDA freqhi / DEC / STA`
    stores the value it loaded -- so one fewer than that many *decrements*
    reach the chip, and a `CMD_PORTADOWN` entry is exactly one decrement.

    `row_calls` is the row in play calls (`tempo_command_value`), i.e.
    `frames_per_row * multiplier`, and the step size is already `1/multiplier`
    of a frame's (`_drum_speed`) -- so the whole thing is counted in calls and
    the single frame comes off as `multiplier` calls. Done that way rather
    than by recovering `frames_per_row` first because a row is not always a
    whole number of frames: W_A_R packs 9 calls at `-S4`, and flooring 9/4 to
    2 would lose an eighth of every sweep. What is kept right is the *travel*,
    not the count.

    Checked against the original: Commando's gate is 3 frames a unit and its
    instrument 13 is played at four rows, giving `(4 - 2) * 3 - 1 = 5` -- and
    a 240 s siddump of subtune 0 has 106 sweeps of exactly 5 steps
    (`0DD0 -> 08D0`). The other 12 are `0DD0 -> 01D0`, longer notes stopped by
    the player's *other* guard, `LDA freqhi,X / BEQ out`, which is the bound
    `_drum_max_steps` already expresses.

    **The frame that comes off is a working frame**, `_gate_calls` of ours:
    under an outer gate of reload O the tempo stretches every row by
    `(O + 1) / O` (`SongSpeeds.exact_row`) and `_drum_speed` shrinks the step
    by the same ratio, so the travel is the player's `(note_rows - 2) * f - 1`
    decrements exactly. Proteus `$090A` (f 2, O 7, `-S7`, 16-call rows) is
    `2 * 16 - 8 = 24` steps of `$20`: `$0300`, the original's fall on all 42
    notes, where `- 7` steps of `$24` read `$0384`.

    Returns None where nothing is known, so an unmeasured record keeps
    whatever the pitch bound alone gave it.
    """
    if note_rows is None or row_calls <= 0:
        return None
    if tick_ratio is not None:
        # An outer gate the TRACK reloads (Rasputin's `$FE nn`) is no `O`
        # `_gate_calls` can see, and our row's calls carry its skipped
        # frames: `row_calls` is `ticks_per_row * multiplier * c`, rounded
        # to a whole call. The block sweeps per TICK, a decrement of a
        # tick's whole `$0100` that `_drum_speed` spreads over `multiplier`
        # calls, so the travel is the player's `(note_rows - 2) *
        # ticks_per_row - 1` ticks and takes that many x `multiplier`
        # entries -- not the wall-clock count the row carries. The row's
        # ticks are recovered by rounding, because `c` is the record's
        # time-weighted mean and `row_calls` the song's one value.
        m = max(1, multiplier)
        ticks_per_row = max(1, round(row_calls / (m * tick_ratio)))
        return max(0, ((note_rows - 2) * ticks_per_row - 1) * m)
    return max(0, (note_rows - 2) * row_calls
               - _gate_calls(max(1, multiplier), gate_skip))


def _noise_tick_frames(sid: SidFile, det: Detection,
                       play_groups: Optional[frozenset] = None) -> int:
    """Frames of noise this player's drum block writes, from its speed gate.

    **It is the speed gate less one, and that is a mechanism rather than a fit.**
    The drum's "is this the note's first vbl" test compares `(duration & $1F) - 1`
    against the note's remaining length, and `lengthleft` decrements once per
    duration *unit* -- not per frame. So the test stays true for as many frames
    as a unit lasts, and the note's own first frame is spent by the init path
    writing the record's waveform to `$D404` after the drum routine has run. What
    reaches the chip is therefore `frames - 1` frames of noise.

    Measured across the 25 corpus files with a drum routine and a pitched record,
    it is exact on 22:

        gate 2 -> run 1   12 files (Monty, Last_V8, Warhawk, Phantoms, ...)
        gate 3 -> run 2   10 files (Commando, Crazy_Comets, Zoids, ...)

    The three exceptions are the noise-throughout class -- a record whose
    waveform carries no waveform bits, which Hubbard's own comment covers
    ("ctrlreg 0 is always noise") -- and one file where no gate is found at all,
    which keeps `NOISE_TICK_FRAMES`.

    This is what the hardcoded 2 was standing in for. It was one frame too long
    for the twelve files whose gate is 2. See H2G-CONVERSION-METHOD.md 7.ggg.

    **Which subtune's gate, though.** This took the mode over every subtune,
    on the reasoning that one odd subtune must not retime a table the whole
    song shares. Commando is what that gets wrong: its gates are
    `(3, 4, 3, 3, 1, None, 1, ...)` -- four songs and fourteen one-frame sound
    effects, so the effects outvote the music and the mode is 1 where the
    original measures a two-frame tick on all five of its pitched drum records
    (371 runs of 2 against nothing else). The subtune to read is the one the
    file itself starts on, `resolve_subtune`'s rule and for its reason: it is
    the subtune a player selects when the user selects none, and therefore the
    one that is the tune.

    Settled by measuring the original rather than by argument. Tracing each of
    the 35 corpus files whose player has the drum routine and taking the modal
    noise-run length over the ADSR pairs of its drum-flagged *pitched* records:

        startSong exact on 27, the mode on 24, of the 28 files whose run is
        short (1-3 frames); startSong is right everywhere the mode is and on
        Commando, Delta and Phantoms_of_the_Asteroid besides.

    The seven files neither derivation fits measure 12-18 frames -- the
    noise-throughout class §7.ggg already documents -- and Sanxion is the one
    genuine miss: it measures 1 where both derivations say 2.
    """
    try:
        speeds = _gw_tempo.find_song_speeds(sid, det if det.can_convert else None)
    except Exception:                                  # noqa: BLE001
        return NOISE_TICK_FRAMES
    raw = speeds.frames if (speeds and speeds.frames) else ()
    # A subtune whose reload exceeds MAX_SANE_SPEED_RELOAD reports None (see
    # SongSpeeds.frames), and a file where that subtune is unreadable -- or
    # every subtune's is -- must not let None reach Counter/`- 1`.
    idx = max(0, getattr(sid, "start_song", 1) - 1)
    # **A record the start subtune never plays is read in the subtunes that do.**
    # One wavetable serves every subtune, and the start subtune's gate is the
    # right approximation for a record it plays; for one it does not, that gate
    # is another subtune's clock. Commando's `$046F` (instrument 10) is played
    # only in subtune 1, whose gate is 4 frames to the start subtune's 3: the
    # player's drum block holds the noise for the unit's `gate - 1` frames, 3 on
    # all 564 of its notes in a 180 s trace, and the start subtune's gate wrote
    # 2. Where the subtunes that play the record agree on one gate that gate is
    # used, otherwise (a record the start subtune plays, or subtunes that
    # disagree, or a gate that cannot be read) the start subtune's stands.
    if play_groups and idx not in play_groups:
        gates = {g: raw[g] for g in play_groups if g < len(raw)}
        if (len(gates) == len(play_groups)
                and len(set(gates.values())) == 1
                and None not in gates.values()):
            idx = min(gates)
    gate = raw[idx] if idx < len(raw) else None
    if gate is None:
        frames = tuple(f for f in raw if f is not None)
        if not frames:
            return NOISE_TICK_FRAMES
        gate = Counter(frames).most_common(1)[0][0]
    if det.drum_gate_off:
        gate = _real_unit_frames(speeds, idx, gate)
    return max(1, gate - 1)


def _real_unit_frames(speeds, idx: int, gate: int) -> int:
    """Real frames the drum block's first duration unit lasts, modal.

    **`drum_gate_off` only.** The speed gate's reload counts working calls, and
    an outer counter that skips the play routine's entry inserts extra frames
    into some units (`SongSpeeds.true_frames`: a gate of 2 skipping one call in
    four makes units of 3, 3 and 2 frames). The drum block's gate mask closes
    when the first unit ends, so under the option -- the only place the gate's
    length is scored -- it is the unit in *frames* that counts: Deep_Strike's
    voice-2 `$0F07` hits read `11 11 81 10 80` (three frames) on 84 of 126,
    where the gate alone gave 2 and `11 11 80` took the noise's gated frame
    away, leaving `noise_run_agreement` nothing to pair (.75 -> .50).

    The modal length is the nearest whole frame; an exact half rounds down so a
    tie keeps the gate's own reading. Never below `gate`.
    """
    skip = speeds.skip_for(idx) if speeds is not None else None
    if not skip:
        return gate
    true = Fraction(gate * (skip + 1), skip)
    return max(gate, math.ceil(true - Fraction(1, 2)))


# The seam a test turns off to see a table at the sweep's old length.
DRUM_SWEEP_UNCAP_S1 = True


def _drum_max_steps(min_note: Optional[int], multiplier: int = 1,
                    gate_skip: Optional[int] = None,
                    capped: bool = True) -> int:
    """Deepest sweep this record can take without wrapping, in wavetable steps.

    This is the block's *first* exit -- `LDA freqhi,X / BEQ out`, the frequency
    reaching zero (section 7.ii) -- and the deepest a Goattracker
    `CMD_PORTADOWN` chain can go without underflowing is exactly the distance
    from the *lowest note the record is played at* down to zero. Falling that
    far from any higher note lands short of silence but still travels most of
    the way, which is the shape a tom has anyway.

    **It is not on its own the musical target**, though this said for three
    versions that "the safety bound and the musical target turn out to be the
    same number". They coincide only where the note lasts long enough for the
    frequency to reach zero before the block's *other* exit -- `LDA
    remaining,X / BEQ out`, the note ending -- fires. Commando's instrument 13
    has room for thirteen steps here and its original takes five, because its
    note is four rows long. `_drum_duration_steps` is that second guard, and
    both are applied.

    `capped=False` drops DRUM_MAX_SWEEP_STEPS and returns the pitch bound
    alone: `_drum_entries` asks for it where `_drum_duration_steps` has
    measured the record's notes, at -S1 (`tests/test_drum_sweep_uncap_s1.py`),
    and where `Detection.drum_tick_ratios` sizes the record on its own clock.

    Returns 0 where no bound is known, so an unknown record keeps the shallow
    two-step form rather than guessing deep.
    """
    if min_note is None:
        return 0
    hi, lo = _drum_speed(multiplier, gate_skip)
    step = (hi << 8) | lo
    if step <= 0:
        return 0
    room = _note_freq(min_note) - DRUM_DEEPEN_MARGIN
    if not capped:
        return max(0, room // step)
    return max(0, min(room // step, DRUM_MAX_SWEEP_STEPS
                      * _gate_calls(max(1, multiplier), gate_skip)))


def _alt_drum_sweep(det: Detection, i: int, lead: int,
                    fmt: str, speed_table: List[tuple], multiplier: int,
                    row_calls: int,
                    note_rows: Optional[dict], min_notes: Optional[dict],
                    arp_style: int, drum: bool) -> Optional[tuple]:
    """`(resolve, frames)` for `_wave_alternate_entries(sweep=)`, or None.

    `convert(drum_alt_fall=...)`: a record that sets bits $01 and $02 gets the
    drum's fall beside the alternation. The block is the one `_drum_entries`
    reads -- the sweep runs `(note_rows - 2)` duration units after the first,
    and a unit is a converted row -- so a note of `rows` rows falls
    `(rows - 2) * row_calls` calls, `multiplier` to the frame, and not past
    the lowest pitch the record is played at (the player's own
    `LDA freqhi / BEQ out`, `_drum_max_steps`' bound in whole `$0100` steps).
    The first sweeping frame reaches the chip where the decrement is spelt
    `DEC shadow,X` (`detect.DRUM_SHADOW_DEC_SHAPE`), so the count is not
    reduced by one as `_drum_duration_steps` does for Warhawk's spelling.
    A record whose notes are not all one length keeps the median's fall: Lightforce's
    two records are played only at six rows (48 notes of 48, `-t 180`).
    **An outer gate does not decline it.** Lightforce's reload-6 counter
    (`gate_skip` 6) paces its duration units, not the effect blocks: the
    emulated player decrements the high byte on 14 consecutive frames of a
    six-row note (`$1068 .. $0368`), so the step is a whole `$0100` per REAL
    frame and the count is `(rows - 2) * row_calls / multiplier` real frames.
    Declined for GTS2 (no speed table) and one call a frame.
    """
    if (not (det.drum_alt_fall or det.drum_alt_sweep)
            or not det.drum_shadow_dec or not drum
            or not (arp_style & 0x01) or fmt != FORMAT_GTS5
            or multiplier < 2 or row_calls <= 0
            or not note_rows or min_notes is None):
        return None
    rows = note_rows.get(i + 1 + lead)
    lowest = min_notes.get(i + 1 + lead)
    if not rows or rows < 3 or lowest is None:
        return None
    frames = ((rows - 2) * row_calls) // multiplier
    room = (_note_freq(lowest) - DRUM_DEEPEN_MARGIN) // DRUM_ALT_FALL_STEP
    frames = min(frames, room)
    if frames < 1:
        return None
    entry = (DRUM_ALT_FALL_STEP >> 8, DRUM_ALT_FALL_STEP & 0xFF)

    def resolve() -> int:
        if entry not in speed_table:
            if len(speed_table) >= _gw_constants.GT_MAX_TABLELEN:
                return 0
            speed_table.append(entry)
        return speed_table.index(entry) + 1
    return resolve, frames


def _drum_speed_index(fmt: str, speed_table: List[tuple],
                      multiplier: int = 1,
                      gate_skip: Optional[int] = None) -> int:
    """1-based speed-table index for the drum's downward sweep, or 0.

    Zero for a GTS2 file for the same reason as _rise_speed_index: it stores no
    speed table, so an index written here would name whatever entry the
    loader's own reconstruction happened to put at that position.
    """
    if fmt != FORMAT_GTS5:
        return 0
    entry = _drum_speed(multiplier, gate_skip)
    if entry not in speed_table:
        if len(speed_table) >= _gw_constants.GT_MAX_TABLELEN:
            return 0
        speed_table.append(entry)
    return speed_table.index(entry) + 1


def _frame_rise_entries(wave: int, fmt: str, speed_table: List[tuple],
                        multiplier: int, gate_skip: Optional[int],
                        start: int, budget: int) -> Optional[tuple]:
    """(left, right) for a record whose high byte rises $01 every frame
    (`detect.FRAME_RISE_SHAPE`), or None where it does not fit.

    The first effect frame stores the byte BEFORE the step, so the note's
    first two frames read its own pitch and the climb starts on the third.
    Our attack frame opens on the call the wavetable first runs on, so entry 0
    and the `2 * multiplier - 1` calls after it hold the waveform for those two
    frames; then a portamento of `$0100` a frame (the drum's step upward)
    loops onto itself. The row is
    never past the frequency table's end in the files that run this, so the
    player's `BEQ` on a wrapped byte is not reproduced.
    """
    index = _drum_speed_index(fmt, speed_table, multiplier, gate_skip)
    if not index:
        return None
    hold = 2 * max(1, multiplier) - 1          # calls after entry 0
    left, right = [wave], [0x00]
    if hold == 1:
        left.append(wave)
        right.append(0x00)
    elif hold > 1:
        left.append(min(hold - 1, WAVE_MAX_DELAY))
        right.append(0x80)
    at = start + len(left)
    left += [WAVECMD_PORTAUP, WAVE_JUMP]
    right += [index, at]
    if len(left) > budget:
        return None
    while len(left) < WAVE_ENTRIES_PER_INSTR:
        left.append(0xFF)
        right.append(0x00)
    return left, right


def _rise_speed_index(fmt: str, speed_table: List[tuple],
                      multiplier: int = 1) -> int:
    """1-based speed-table index for the effect byte's chromatic rise, or 0.

    Effect bit $02 makes the player raise the note by one semitone every four
    frames, for as long as the note is held: `$13A2 LDA effect / AND #$02`,
    then `LDA $15BF / AND #$03 / BNE` -- the global frame counter, so it acts
    only on every fourth frame -- then `INC $157F,X`, the voice's note index,
    and a rewrite of $D400/$D401 from the frequency table. 252 instrument
    records across 59 corpus files set it, and H2G read none of them.

    Goattracker cannot step a note from the wavetable without spending one
    entry per semitone, which the fixed five-entry-per-instrument layout has
    no room for. It *can* glide at a note-relative rate: readme.txt:171 says a
    speed-table left side with bit $80 set selects a realtime-calculated
    speed, and gplay.c:539-547 then computes it as the semitone interval at
    the current note shifted right by the table's right byte. A shift of 2 is
    a quarter of a semitone per frame -- the player's rate exactly, as a
    continuous glide rather than four-frame steps. That approximation is
    deliberate and is the only part of this mapping that is not literal.

    "Per frame" holds only at -S1: the shift is applied once per play call, so
    each doubling of the call rate needs one more shift to keep the same rate
    per frame. The multipliers this converter emits are 2 and 3 (ceil(3/f),
    f in 1..2), and 3 is not a power of two -- shift 4 divides by four where
    three is wanted, which is the closest either neighbouring shift gets.
    Recorded rather than hidden: at -S3 the rise glides 3/4 of the player's
    rate, where before this it glided three times it.

    Returns 0 for a GTS2 file, which has no stored speed table: its loader
    builds one from instrument vibrato bytes and *pattern* command columns
    only (gsong.c:285, :311-321) and reads the wavetable verbatim, so an index
    written here would name whatever entry happened to land at that position.
    """
    if fmt != FORMAT_GTS5:
        return 0
    entry = (SPEED_NOTE_RELATIVE, RISE_SHIFT + _rate_shift(multiplier))
    if entry not in speed_table:
        if len(speed_table) >= _gw_constants.GT_MAX_TABLELEN:
            return 0
        speed_table.append(entry)
    return speed_table.index(entry) + 1


def _record_voice(instr_voices: Optional[dict], instr: int) -> Optional[int]:
    """The voice `instr` is mostly played on, or None if no pattern names it.

    A per-voice effect has no single right answer for an instrument two voices
    share, and the first version of this refused those outright -- emit
    nothing rather than pick. **Measured, picking is better.** Ninja's GT 12
    is played on voices 1 and 3; refusing it left `onset` at 60% and taking
    its busier voice puts it at 80%, with `melody`, `seq`, `noise` and every
    other dimension unmoved and `wave` inside a point. The reason the choice
    is cheap here is visible in the tables it indexes: the alternates for
    those two voices are `$11` and `$15`, triangle either way, so the wrong
    half of the guess is wrong about the ring bit and right about the
    waveform.

    Weighted by rows *and* by how often the orderlists play the pattern
    holding them (`tracks.instrument_voices`), so "mostly" is about how much
    of the tune sounds that way rather than about how the patterns were
    written. None only where nothing names the instrument at all.
    """
    if not instr_voices:
        return None
    per = instr_voices.get(instr)
    if not per:
        return None
    return max(per, key=per.get)


def _loop_of(left: List[int], right: List[int], start: int) -> Optional[tuple]:
    """(loop start, jump index) of a block whose first jump loops back into
    it, both as indices into the block; None for a block that stops."""
    j = next((k for k, b in enumerate(left) if b == WAVE_JUMP), None)
    if j is None:
        return None
    t = right[j] - start
    if not 0 <= t < j:
        return None
    return t, j


def _wave_follow(table: List[tuple], pos: int) -> Optional[int]:
    """`pos` (1-based) past any jumps: the entry the player executes there,
    0 for a stop (`FF/00`), None for a position outside the table or a ring
    of jumps."""
    for _ in range(len(table) + 1):
        if not 1 <= pos <= len(table):
            return None
        left, right = table[pos - 1]
        if left != WAVE_JUMP:
            return pos
        if right == 0:
            return 0
        pos = right
    return None


def _same_wave_stream(ta: List[tuple], a: int, tb: List[tuple],
                      b: int) -> bool:
    """Whether position `a` of table `ta` and `b` of `tb` (1-based) execute
    the same entries call for call, forever: both walks are followed through
    their jumps (which cost no call) until the pair of positions repeats or
    both stop together. Exact, not sampled -- the walk is finite because the
    tables are."""
    seen = set()
    while True:
        a, b = _wave_follow(ta, a), _wave_follow(tb, b)
        if a is None or b is None:
            return False
        if a == 0 or b == 0:
            return a == b
        if (a, b) in seen:
            return True
        seen.add((a, b))
        if ta[a - 1] != tb[b - 1]:
            return False
        a, b = a + 1, b + 1


def _entered_record_block(block: tuple, entries: List[tuple],
                          record_start: int):
    """A gate phase clone's block as an entry into its record's.

    The gated nibble shapes (`nibble_gate_runs`) are one frame cycle entered
    at different points, and a residue's block is often the record's own
    played from a later entry: Las_Vegas_Video_Poker's one-step records play
    `base1 arp2 | base1 arp1 base1 arp2` at residue 3 and `base1 arp1 base1
    arp2 ...` at residue 1, which is the same block from its fifth entry.
    Returns that entry's position (an int: the clone needs no entries of its
    own), else the shortest prefix of the clone's block followed by a jump
    to the record entry its remainder equals (a tuple, as `block`), else
    None. `block` is laid out at position 1 on a table of its own (its jumps
    land inside it); every candidate is checked by `_same_wave_stream`
    against the record's entries in `entries`, so what the clone sounds is
    exactly what its own block would have. The prefix holds no jump, and no
    other entry names a position, so it plays the same wherever it lands."""
    left, right = block
    own = list(zip(left, right))
    targets = []
    k = record_start
    while 1 <= k <= min(len(entries), _gw_constants.GT_MAX_TABLELEN):
        if entries[k - 1][0] == WAVE_JUMP:
            break
        targets.append(k)
        k += 1
    for p in range(len(left)):
        if p and left[p - 1] == WAVE_JUMP:
            break
        for x in targets:
            if _same_wave_stream(own, 1 + p, entries, x):
                if p == 0:
                    return x
                return (list(left[:p]) + [WAVE_JUMP],
                        list(right[:p]) + [x])
    return None


def _shared_loop_block(block: tuple, start: int, entries: List[tuple],
                       record_start: int) -> tuple:
    """A phase clone's block with its loop replaced by a jump into its
    record's, where the two loops are the same cycle entered at different
    points -- which a residue is, for every shape that unrolls the counter's
    cycle (the duty loop, the parity shapes' two-entry loop). Checked, not
    assumed: the clone's loop entries must equal a rotation of the record's
    exactly, jumps aside; otherwise the block is returned whole.

    The jump costs no call (gplay.c reads a `$FF` on the entry after the one
    it executes), so the prefix followed by a jump to the record's entry `x`
    plays the record's loop from `x`, wraps at the record's own jump, and
    sounds what the clone's own loop would have. Game_Killer's -S9 duty
    blocks are 10-16 entries, and without this two of its eight clones did
    not fit the 255-entry table."""
    left, right = block
    mine = _loop_of(left, right, start)
    if mine is None:
        return block
    rl, rr = [], []
    k = record_start - 1
    while k < len(entries):
        rl.append(entries[k][0])
        rr.append(entries[k][1])
        if entries[k][0] == WAVE_JUMP:
            break
        k += 1
    theirs = _loop_of(rl, rr, record_start)
    if theirs is None:
        return block
    a, j = mine
    b, jr = theirs
    loop = list(zip(left[a:j], right[a:j]))
    ring = list(zip(rl[b:jr], rr[b:jr]))
    if len(loop) != len(ring) or WAVE_JUMP in left[a:j]:
        return block
    for x in range(len(ring)):
        if ring[x:] + ring[:x] == loop:
            return (left[:a] + [WAVE_JUMP],
                    right[:a] + [(record_start + b + x) & 0xFF])
    return block


def _wavetable_layout_once(sid: SidFile, det: Detection, instr_used: int,
                      effects: bool, fmt: str, speed_table: List[tuple],
                      multiplier: int, min_notes: Optional[dict],
                      lead: int, two_stage: bool = False,
                      sfx_drum: bool = False,
                      wave_program: bool = False, pitch_seq: bool = False,
                      note_rows: Optional[dict] = None,
                      row_calls: int = 0,
                      no_test_restart: bool = False,
                      voice_two_stage: bool = False,
                      instr_voices: Optional[dict] = None,
                      gate_skip: Optional[int] = None,
                      real_firstwave_instruments: tuple = (),
                      arps: Optional[List[tuple]] = None,
                      arp_phases: Optional[dict] = None,
                      arp_gate_phases: Optional[dict] = None,
                      arp_tie_rows: Optional[dict] = None,
                      pitch_phases: Optional[dict] = None,
                      clones: Optional[List[tuple]] = None,
                      clone_starts: Optional[list] = None,
                      phase_clones: Optional[List[tuple]] = None,
                      phase_clone_starts: Optional[list] = None,
                      tie_blocks: Optional[List[tuple]] = None,
                      tie_block_starts: Optional[list] = None,
                      phase_probe: Optional[List[tuple]] = None,
                      phase_block_probe: Optional[dict] = None,
                      attack_holds: Optional[List[int]] = None,
                      attack_hold_starts: Optional[list] = None,
                      cut_records: Optional[List[int]] = None,
                      cut_starts: Optional[list] = None,
                      cut_probe: Optional[dict] = None,
                      wave_alternate: bool = False,
                      log=None,
                      instr_row_calls: Optional[dict] = None,
                      hold_travel: bool = False,
                      eor_phases: Optional[dict] = None,
                      note_pitches: Optional[dict] = None,
                      eor_span: Optional[list] = None,
                      note_spans: Optional[dict] = None,
                      eor_library_out: Optional[list] = None,
                      clone_reserve: int = 0,
                      unplaced: Optional[list] = None,
                      tie_late: bool = False,
                      note_longest: Optional[dict] = None,
                      dead: frozenset = frozenset()) -> tuple:
    """(entries, starts, arp_starts) for the whole wavetable, laid out in order.

    `dead` is the 0-based records no pattern names, where the caller is about
    to drop their blocks anyway (`dead_blocks`): the first of them is laid out
    in the five entries a record is owed and the others start where it does,
    so the rows are there for the blocks that follow.

    `clone_reserve` entries are held back from every record's budget for the
    phase clones laid out after them (`_wavetable_layout` asks for it), and
    `unplaced` collects the size of each phase clone's block that found no
    room, which is what it asks with.

    Every instrument used to own exactly `WAVE_ENTRIES_PER_INSTR` entries at
    `index * 5 + 1`, which is why the drum sweep could never be more than two
    steps deep (section 7.tt): three of the five go to the attack, the gate-off
    waveform and the stop. Laying the table out sequentially and *recording*
    each start -- the shape `_pulse_layout` already uses, and for the same
    reason -- lets a record be longer than five when it has something to say.

    Two properties hold it together:

    * **Nothing shrinks.** Every block is padded back up to
      `WAVE_ENTRIES_PER_INSTR`, so a file where no record grows lays out byte
      for byte as it always did. That is what makes the change verifiable
      rather than merely plausible.
    * **Nobody starves.** Each record's budget is what remains after reserving
      the five entries every *later* record is owed, so a deep sweep early in
      the table can never push a later instrument out of it.

    `arps` (the interleaved engine's `$83`, see patterns.ILV_ARP) appends one
    block per distinct `(record, operand)` pair AFTER every instrument's, so no
    instrument's start moves and a file with no arpeggios lays out byte for
    byte as before. `arp_starts` is parallel to `arps`; a pair the table has no
    room for gets **no entry at all** rather than a truncated one, and
    `build_sng` clears the command that pointed at it -- a wavetable row is
    executed whatever happens to be in it, so a short block is worse than none.
    """
    entries: List[tuple] = []
    starts: List[int] = []
    for _ in range(lead):
        starts.append(len(entries) + 1)
        entries += [(0x09, 0x00), (0xFF, 0x00),
                    (0x00, 0x00), (0x00, 0x00), (0x00, 0x00)]
    n = max(instr_used - lead, 0)
    # Bit $02's residues on the original's gate clock (`EorPhase.family` >= 0)
    # jump into one set of cycles (`wave_eor.eor_library`), laid out right
    # after the leading blocks so that its positions are the same whichever
    # record or probe asks. Only a file whose walk named such a residue has
    # one, and its records start after it.
    eor_lib = None
    if det.wave_eor is not None and effects:
        pooled = [(gt - lead - 1, r) for gt, r in (eor_phases or {}).items()]
        pooled += [(rec - lead - 1, r) for rec, _c, r in (phase_clones or [])]
        pooled += [(rec - lead - 1, r) for rec, r, _x in (phase_probe or [])]
        pooled += [(rec - lead - 1, r) for rec, r in (phase_block_probe or {})]
        waves = set()
        for i_, r in pooled:
            if isinstance(r, EorPhase) and r.family >= 0 and 0 <= i_ < n:
                w_ = sid.data[det.instr_start + i_ * det.instr_stride + 2]
                waves.add((w_, w_ ^ det.wave_eor.mask))
        if waves:
            eor_lib = eor_library(sorted(waves), multiplier, len(entries) + 1,
                                  detours=has_skip_rows(det, multiplier))
            entries += list(zip(eor_lib.left, eor_lib.right))
            if eor_library_out is not None:
                eor_library_out[:] = [eor_lib]
            # The program a note's last row points the voice at to end the
            # ring (`wave_eor.eor_stop_pass`), right behind the cycles.
            if eor_span is not None:
                eor_span[:] = [eor_lib.start, len(entries), len(entries) + 1]
            entries += list(EOR_STOP_PROGRAM)
    # The fixed-interval block's counter mask, read once for the file: a duty
    # mask ($02, $04, $07) sends every arpeggio record to
    # `fixed_arp_duty_entries`, the parity mask ($01) keeps the shapes below.
    # Gated on `effects` exactly as each record's read of the +7 byte is.
    arp_mask = (_gw_primitives.fixed_arp_mask(sid, det)
                if effects and det.arp_fixed_up else None)
    def record_entries(i: int, start: int, budget: int,
                       step: Optional[int] = None,
                       hold_attack: bool = False,
                       phase=None, toggled: bool = False,
                       cut_out: Optional[list] = None,
                       keep_slide: bool = False,
                       plain: bool = False) -> tuple:
        # `plain` is the program without bit $01's stored-waveform fall
        # (`goatwriter.stored_fall`): the fall's relative notes belong to the
        # record's own notes, not to a block derived from its program.
        # `phase` is a phase clone's residue: an int is the fixed arp's
        # (`arp_phase`), a tuple bit $10's phase cells (`pitch_phase`,
        # `pitch_seq_phase_split_plan`), a `GatePhase` the gated nibble
        # record's residue modulo lcm(P, O) (`nibble_gate_phase_split_plan`):
        # its counter residue and its gate phase both. An `EorPhase` is bit
        # $02's EOR toggle (`wave_eor_split_plan`), laid over the block the
        # record gets with no residue at all; the record's own block takes
        # its majority from `eor_phases` the same way.
        gt_number = i + lead + 1
        # A `NotePitch` is `note_pitch_split`'s class: the record's own
        # program laid out for that one note's pitch alone.
        only = phase if isinstance(phase, NotePitch) else None
        if only is not None:
            phase = None
        eor = phase if isinstance(phase, EorPhase) else None
        if eor is not None:
            phase = None
        elif eor_phases and not toggled:
            eor = eor_phases.get(gt_number)
        if eor is not None:
            return wave_eor_block(
                sid, det, i, eor,
                record_entries(i, start, budget, step, hold_attack, phase,
                               toggled=True),
                multiplier, start, budget,
                written=(no_test_restart
                         or gt_number in real_firstwave_instruments),
                library=eor_lib)
        gate = phase if isinstance(phase, GatePhase) else None
        if gate is not None:
            phase = gate.residue % gate.period
        pitch = phase if isinstance(phase, tuple) else None
        if pitch is not None:
            phase = None
        # Must agree with _write_instruments' own per-instrument decision, or
        # the wavetable's own first entry and the instrument record's
        # firstwave byte disagree about who writes frame 0 -- exactly the
        # mismatch that made real_firstwave_instruments alone (without this)
        # cost ACE_II melody 100% -> 88% instead of fixing it: the record's
        # byte writes the real waveform on frame 0 AND the wavetable's entry 0
        # still assumed a testbit lead-in and wrote its own, one frame later.
        gt_number = i + lead + 1
        instrument_written = no_test_restart or gt_number in real_firstwave_instruments
        return _wavetable_entries(sid, det, i, effects, fmt, speed_table,
                                  multiplier, min_notes, lead,
                                  start=start, budget=budget,
                                  two_stage=two_stage,
                                  sfx_drum=sfx_drum,
                                  wave_program=wave_program,
                                  pitch_seq=pitch_seq,
                                  note_rows=note_rows,
                                  # The drum's duration bound, its only
                                  # reader: the row THIS record is played at
                                  # (`_record_row_calls`), not the file's.
                                  # Warhawk's `$0F0A` plays only in 16-call
                                  # subtunes and was charged the 8-call row
                                  # of its one-frame sound effects: 9 steps,
                                  # `$0144`, where the original falls `$0300`.
                                  row_calls=_record_row_calls(
                                      instr_row_calls, gt_number, row_calls),
                                  no_test_restart=instrument_written,
                                  voice_two_stage=voice_two_stage,
                                  voice=_record_voice(instr_voices,
                                                      gt_number),
                                  sfx_stray=bool(
                                      sfx_drum and det.sfx_pitch >= 0
                                      and stray_drum_record(
                                          instr_voices, gt_number,
                                          det.sfx_voice)),
                                  gate_skip=gate_skip,
                                  arp_phase=(phase if phase is not None
                                             else None if arp_phases is None
                                             else arp_phases.get(gt_number)),
                                  arp_mask=arp_mask,
                                  arp_step_calls=step,
                                  hold_attack=hold_attack,
                                  pitch_phase=(pitch if pitch is not None
                                               else None if pitch_phases is None
                                               else pitch_phases.get(
                                                   gt_number)),
                                  arp_tie_row=(None if arp_tie_rows is None
                                               else arp_tie_rows.get(
                                                   gt_number)),
                                  wave_alternate=wave_alternate,
                                  log=log,
                                  arp_gate_phase=(
                                      gate.residue if gate is not None
                                      else None if arp_gate_phases is None
                                      or phase is not None
                                      else arp_gate_phases.get(gt_number)),
                                  hold_travel=hold_travel,
                                  pitches=({only.note: 1} if only is not None
                                           else None if note_pitches is None
                                           else note_pitches.get(gt_number)),
                                  spans=(None if note_spans is None
                                         else note_spans.get(gt_number)),
                                  cut_out=cut_out,
                                  keep_slide=keep_slide,
                                  stored_fall=not plain,
                                  tie_late=tie_late,
                                  # The subtunes that play this record: the
                                  # drum tick is sized by THEIR speed gate
                                  # when the start subtune is not one.
                                  play_groups=getattr(
                                      instr_row_calls, "play_groups",
                                      {}).get(gt_number),
                                  longest_calls=(
                                      None if note_longest is None
                                      else note_longest.get(gt_number)))

    if phase_probe is not None:
        # `fixed_arp_phase_split_plan`'s question, asked before the table is
        # laid out: does (record, residue) emit anything but the record's own
        # block? Both at one start and the whole table's room, so only the
        # phase differs. Answered into `phase_probe`'s third slot.
        for k, (record, residue, _) in enumerate(phase_probe):
            i = record - lead - 1
            phase_probe[k] = (record, residue, 0 <= i < n and (
                record_entries(i, 1, _gw_constants.GT_MAX_TABLELEN, phase=residue)
                != record_entries(i, 1, _gw_constants.GT_MAX_TABLELEN)))
        return entries, starts, []
    if phase_block_probe is not None:
        # The block itself, for the plan to tell two residues' apart:
        # {(record, residue): its entries at position 1}, None past the table.
        for (record, residue) in list(phase_block_probe):
            i = record - lead - 1
            got = (record_entries(i, 1, _gw_constants.GT_MAX_TABLELEN,
                                  phase=residue) if 0 <= i < n else None)
            phase_block_probe[(record, residue)] = (
                None if got is None
                else ((got,),) if isinstance(got, int)
                else tuple(tuple(side) for side in got))
        return entries, starts, []
    if cut_probe is not None:
        # `cut_note_plan`'s question: the call ranges of the slide frames a
        # played note can end on, per record, from the program that declines
        # them. Answered into `cut_probe` ({GT number: [(first, last)]}).
        for gt_number in list(cut_probe):
            i = gt_number - lead - 1
            frames: list = []
            if 0 <= i < n:
                record_entries(i, 1, _gw_constants.GT_MAX_TABLELEN,
                               cut_out=frames)
            cut_probe[gt_number] = frames
        return entries, starts, []
    cut_split = set(cut_records or ())
    stub = 0                            # where the dead records all start
    for i in range(n):
        start = len(entries) + 1
        if stub and i in dead:
            starts.append(stub)
            continue
        reserved = WAVE_ENTRIES_PER_INSTR * (
            n - i - 1 - sum(1 for k in dead if k > i) + bool(
                not stub and any(k > i for k in dead)))
        budget = max(WAVE_ENTRIES_PER_INSTR,
                     _gw_constants.GT_MAX_TABLELEN - len(entries) - reserved
                     - clone_reserve)
        if i in dead:
            stub, budget = start, WAVE_ENTRIES_PER_INSTR
        got = record_entries(i, start, budget,
                             keep_slide=i in cut_split)
        if det.arp_gate_lattice and i not in dead and det.effect_arp:
            fx = det.instr_start + i * det.instr_stride + 7
            if (fx < len(sid.data) and sid.data[fx] & 0x04
                    and sid.data[fx] >> 4):
                note_program(det, i, got, record_entries(
                    i, 1, _gw_constants.GT_MAX_TABLELEN))
        if isinstance(got, int):
            # A residue the library holds whole: the record starts INSIDE it.
            starts.append(got)
            continue
        left, right = got
        starts.append(start)
        entries += list(zip(left, right))

    arp_starts: List[int] = []
    # A chord block depends only on the source's program and the chord, so
    # two records with one program share it (Hollywood or Bust: 129 chorded
    # notes over 20 records would not fit one block per pair).
    chord_blocks: dict = {}
    for record, operand in (arps or []):
        if isinstance(operand, _gw_lfo_wave.LfoPhase):
            # The record's LFO program from another walk index
            # (`lfo_wave.lfo_phase_pointers`); a block that does not fit gets
            # row 0 and its pointer rows are cleared back onto the record's
            # own (modal) program.
            # It jumps into the record's own cycle, so only where the
            # record's block IS its LFO program, re-derived and compared.
            start = len(entries) + 1
            base = det.instr_start + record * det.instr_stride
            modal = det.lfo_wave_phases.get(record + lead + 1)
            block = None
            if (modal is not None and 0 <= base + 2 < len(sid.data)
                    and 0 <= record + lead < len(starts)):
                own_at = starts[record + lead]
                own = _gw_lfo_wave.lfo_wave_entries(
                    sid, det, record, modal, sid.data[base + 2],
                    list(speed_table), own_at, _gw_constants.GT_MAX_TABLELEN,
                    multiplier)
                if (own is not None and own_at >= 1
                        and entries[own_at - 1:own_at - 1 + len(own[0])]
                        == list(zip(*own))):
                    block = _gw_lfo_wave.lfo_wave_entries(
                        sid, det, record, operand.idx, sid.data[base + 2],
                        speed_table, start,
                        _gw_constants.GT_MAX_TABLELEN - len(entries),
                        multiplier,
                        cycle_at=_gw_lfo_wave.cycle_row(
                            sid, det, record, modal, own_at, multiplier))
            if block is None:
                arp_starts.append(0)
                continue
            arp_starts.append(start)
            entries += list(zip(*block))
            continue
        # A `ChordArp` is the command-table engine's `$82` chord
        # (h2g/cmd_chord.py); an int is the interleaved engine's `$83`.
        chord = isinstance(operand, ChordArp)
        offsets = None if chord else _arp_offsets(operand)
        start = len(entries) + 1
        block = None
        shared = None
        if ((chord or offsets is not None)
                and 0 <= record < len(starts) - lead):
            src = starts[record + lead] - 1
            source = entries[src:]
            if det.stored_wave_fall is not None and record < n:
                # A block derived from the record's program reads the program
                # the record had before the fall (shipped chord blocks
                # unchanged): the fall's rows would replay as a waveform
                # sequence ending on the alternation's noise half.
                bare = record_entries(record, 1,
                                      _gw_constants.GT_MAX_TABLELEN,
                                      plain=True)
                if bare is not None and not isinstance(bare, int):
                    source = list(zip(*bare))
            if chord:
                program = []
                for left_, _r in source:
                    program.append(left_)
                    if left_ == WAVE_JUMP or len(program) > 64:
                        break
                shared = (tuple(program), operand)
                if shared in chord_blocks:
                    arp_starts.append(chord_blocks[shared])
                    continue
            block = (_chord_block(source, operand, multiplier, start)
                     if chord else
                     _arp_block(source, offsets, multiplier, start))
        if block is None or start - 1 + len(block[0]) > _gw_constants.GT_MAX_TABLELEN:
            arp_starts.append(0)
            continue
        arp_starts.append(start)
        if shared is not None:
            chord_blocks[shared] = start
        entries += list(zip(*block))
    # `tempo_duty_split_plan`'s clones, last, so no record's start moves: the
    # record's own entries at the clone's step. One that does not fit gets
    # start 0 and the caller points the clone at its record's block.
    for record, _clone, step in (clones or []):
        i = record - lead - 1
        start = len(entries) + 1
        block = None
        if 0 <= i < n and len(entries) < _gw_constants.GT_MAX_TABLELEN:
            block = record_entries(i, start, _gw_constants.GT_MAX_TABLELEN - len(entries),
                                   step)
        if isinstance(block, int):
            if clone_starts is not None:
                clone_starts.append(block)
            continue
        if block is None or start - 1 + len(block[0]) > _gw_constants.GT_MAX_TABLELEN:
            if clone_starts is not None:
                clone_starts.append(0)
            continue
        if clone_starts is not None:
            clone_starts.append(start)
        entries += list(zip(*block))
    # `fixed_arp_phase_split_plan`'s clones, after the tempo clones and for
    # the same reason: the record's own entries at the clone's residue. One
    # that does not fit, or whose block is the record's, gets start 0 and
    # the caller points it at its record's block.
    # `tie_blocks` ((record GT number, residue) pairs, `build_sng`'s tie
    # respell) are laid out right after them by the same code: a block for
    # a tie landing on a residue no clone of the record covers. Their starts
    # go to `tie_block_starts`, not to the clones'.
    jobs = ([(r, x, phase_clone_starts, False)
             for r, _c, x in (phase_clones or [])]
            + [(r, x, tie_block_starts, True) for r, x in (tie_blocks or [])])
    for record, residue, sink, for_tie in jobs:
        i = record - lead - 1
        start = len(entries) + 1
        block = None
        entered = None
        # A residue on the original's gate clock jumps into the library by
        # its own address, so the record-entry searches below do not apply.
        clocked = isinstance(residue, EorPhase) and residue.family >= 0
        # Every phase clone (gate, fixed-arp int, pitch-seq tuple) may enter;
        # a tie block keeps its own layout unless it is a GatePhase one
        # (`test_tie_phase_blocks` pins the no-room spelling).
        if (not clocked and 0 <= i < n
                and (isinstance(residue, GatePhase) or not for_tie)):
            # Laid out at position 1 and the whole table's room, exactly as
            # `phase_probe` asks its question, then entered into the
            # record's block where it can be (`_entered_record_block`): the
            # shape must not change with how full the table already is.
            # Where it cannot be, the clone gets a block of its own below.
            room = _gw_constants.GT_MAX_TABLELEN
            alone = record_entries(i, 1, room, phase=residue)
            if (alone is not None
                    and alone != record_entries(i, 1, room)):
                entered = _entered_record_block(alone, entries,
                                                starts[i + lead])
        if isinstance(entered, int):
            if sink is not None:
                sink.append(entered)
            continue
        if entered is not None:
            block = entered
        elif 0 <= i < n and len(entries) < _gw_constants.GT_MAX_TABLELEN:
            room = _gw_constants.GT_MAX_TABLELEN - len(entries)
            block = record_entries(i, start, room, phase=residue)
            if block == record_entries(i, start, room):
                block = None
            elif isinstance(block, int):
                if sink is not None:
                    sink.append(block)
                continue
            elif block is not None and not clocked:
                # Its loop is the record's entered elsewhere, mostly: share it.
                block = _shared_loop_block(block, start, entries,
                                           starts[i + lead])
        if block is None or start - 1 + len(block[0]) > _gw_constants.GT_MAX_TABLELEN:
            if sink is not None:
                sink.append(0)
            if (unplaced is not None and not for_tie and not clocked
                    and 0 <= i < n):
                # What it would have taken, if it is a block of its own.
                room = _gw_constants.GT_MAX_TABLELEN
                alone = record_entries(i, 1, room, phase=residue)
                if (alone is not None and not isinstance(alone, int)
                        and alone != record_entries(i, 1, room)):
                    unplaced.append(len(alone[0]))
            if log and for_tie:
                log(f"tie phase block: {record:02X} at residue {residue} "
                    "has no room in the wavetable; its ties keep the old "
                    "spelling")
            elif log:
                kind = ("pitch phase split" if isinstance(residue, tuple)
                        else "gate phase split"
                        if isinstance(residue, GatePhase)
                        else "arp phase split")
                log(f"{kind}: clone of {record:02X} at residue "
                    f"{residue} has no block of its own")
            continue
        if sink is not None:
            sink.append(start)
        entries += list(zip(*block))
    # `_attack_hold_records`' second programs, after everything else for the
    # same reason: the record's own block with the fixed attack pitch held
    # (`hold_attack`), which `_attack_hold_pass` points the notes the
    # player's vibrato gate skips at. A record whose held block is the same
    # as its own (no fixed pitch reached it) gets start 0 and no entries.
    for i in (attack_holds or []):
        start = len(entries) + 1
        block = None
        if 0 <= i < n and len(entries) < _gw_constants.GT_MAX_TABLELEN:
            room = _gw_constants.GT_MAX_TABLELEN - len(entries)
            block = record_entries(i, start, room, hold_attack=True)
            if block == record_entries(i, start, room) or isinstance(block, int):
                block = None
        if block is None or start - 1 + len(block[0]) > _gw_constants.GT_MAX_TABLELEN:
            if attack_hold_starts is not None:
                attack_hold_starts.append(0)
            continue
        if attack_hold_starts is not None:
            attack_hold_starts.append(start)
        entries += list(zip(*block))
    # `cut_note_plan`'s second programs, last: the record's own block with
    # the first slide frame declined (the program the notes that end on it
    # are pointed at by `_cut_note_pass`). The record's main block, laid out
    # above, keeps that frame. A record with no room gets start 0 and the
    # caller keeps it whole on the declining program.
    for i in (cut_records or []):
        start = len(entries) + 1
        block = None
        if 0 <= i < n and len(entries) < _gw_constants.GT_MAX_TABLELEN:
            room = _gw_constants.GT_MAX_TABLELEN - len(entries)
            block = record_entries(i, start, room)
            if isinstance(block, int):
                block = None
        if block is None or start - 1 + len(block[0]) > _gw_constants.GT_MAX_TABLELEN:
            if cut_starts is not None:
                cut_starts.append(0)
            continue
        if cut_starts is not None:
            cut_starts.append(start)
        entries += list(zip(*block))
    return entries, starts, arp_starts


def _wavetable_layout(*args, **kwargs) -> tuple:
    """`_wavetable_layout_once`, with room kept for a phase clone that has none.

    The table is laid out greedily: every record, then the clones. A record's
    budget is whatever the earlier records left, less five for each later one,
    so entries that come free early in the table go to the NEXT record that
    can use more than five -- and the clones, laid out last, get what is left
    of that. Bump_Set_Spike showed the order costs: GT 13 gave 25 entries
    back (`patterns.median_played_durations`) and GT 16 and 18 took 22 of them
    to complete a gate-off nibble shape, so GT 2's two clones (21 entries a
    block) still found no room. Handing the same entries to the clone instead
    reads `aud` 0.9058 -> 0.9065 and `tie_agreement` 0.591 -> 0.609 on the
    file, where the greedy order read 0.9053 and 0.591 (v0.5.541, 180 s,
    presets).

    So a clone with no room asks for the least that makes room: records are
    laid out again with `clone_reserve` entries held back, the smallest value
    (found by bisection) at which every clone that lacked room has it. A table
    where they all fit already is laid out once, as before; one where no
    reserve places them (the records are at their five already) keeps the
    greedy layout.
    """
    if (kwargs.get("phase_clones") is None or not kwargs.get("phase_clones")
            or kwargs.get("phase_probe") is not None
            or kwargs.get("phase_block_probe") is not None):
        return _wavetable_layout_once(*args, **kwargs)

    def trial(reserve: int) -> list:
        scratch = dict(kwargs)
        for key in ("clone_starts", "phase_clone_starts", "tie_block_starts",
                    "attack_hold_starts"):
            if scratch.get(key) is not None:
                scratch[key] = []
        if scratch.get("eor_span") is not None:
            scratch["eor_span"] = []
        scratch["log"] = None
        scratch["eor_library_out"] = None
        short: list = []
        _wavetable_layout_once(*args, clone_reserve=reserve, unplaced=short,
                               **scratch)
        return short

    short = trial(0)
    reserve = 0
    if short:
        hi = sum(short)
        if not trial(hi):
            lo = 0                     # trial(lo) places nothing; trial(hi) all
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if trial(mid):
                    lo = mid
                else:
                    hi = mid
            reserve = hi
    return _wavetable_layout_once(*args, clone_reserve=reserve, **kwargs)


# Keywords that decide a RECORD's own entries; the rest (clones, probes, arp
# blocks, the lists they fill) only add blocks after them.
_CHAIN_GUARD_DROP = ("arps", "arp_starts", "clones", "clone_starts",
                     "phase_clones", "phase_clone_starts", "tie_blocks",
                     "tie_block_starts", "phase_probe", "phase_block_probe",
                     "attack_hold_starts", "cut_starts", "cut_probe",
                     "eor_span", "eor_library_out", "unplaced",
                     "clone_reserve", "dead", "log")


def _record_lengths(starts: list, lead: int, n: int, total: int) -> list:
    """Entries each record occupies, from the starts the layout recorded."""
    marks = [starts[i] for i in range(lead, min(len(starts), lead + n))]
    return [(marks[k + 1] if k + 1 < len(marks) else total + 1) - marks[k]
            for k in range(len(marks))]


def chain_is_safe(args: tuple, kwargs: dict) -> bool:
    """Whether the chained two-stage stage (`attack.TWO_STAGE_CHAIN`) leaves
    every record the shape it had without it.

    The chain spends entries early in the table, and a later record's
    LARGER shape (a 14-entry arpeggio program, a drum sweep) only fits in
    what is left, while the layout reserves it just five. W_A_R's table is
    250 of 255 entries full: with the chain its record 11 fell back from its
    arpeggio to the plain shape and pitch agreement went 100% -> 96%
    (C:/t/go-go-dash-sync-flashes-record-13). So the layout is laid out both
    ways on the record-deciding keywords alone, and the chain stands only if
    no record is shorter with it than without. Decided once per detection,
    so every later layout call of the build agrees.
    """
    det = args[1]
    cached = getattr(det, "_two_stage_chain_ok", None)
    if cached is not None:
        return cached
    reduced = {k: v for k, v in kwargs.items() if k not in _CHAIN_GUARD_DROP}
    lead = args[8] if len(args) > 8 else kwargs.get("lead", 1)
    n = max(args[2] - lead, 0)
    saved = _gw_attack.TWO_STAGE_CHAIN
    try:
        _gw_attack.TWO_STAGE_CHAIN = True
        used0 = _gw_attack.CHAIN_USED[0]
        on_e, on_s, _ = _wavetable_layout_once(*args, **dict(reduced))
        used = _gw_attack.CHAIN_USED[0] != used0
        if not used:
            ok = True
        else:
            _gw_attack.TWO_STAGE_CHAIN = False
            off_e, off_s, _ = _wavetable_layout_once(*args, **dict(reduced))
            on_l = _record_lengths(on_s, lead, n, len(on_e))
            off_l = _record_lengths(off_s, lead, n, len(off_e))
            ok = all(a >= b for a, b in zip(on_l, off_l))
    finally:
        _gw_attack.TWO_STAGE_CHAIN = saved
    try:
        det._two_stage_chain_ok = ok
    except AttributeError:
        pass
    return ok


def _wavetable_layout_guarded(*args, **kwargs) -> tuple:
    """`_wavetable_layout` with the two-stage chain only where
    `chain_is_safe` says it starves no record. What `build_sng` calls."""
    if not _gw_attack.TWO_STAGE_CHAIN or chain_is_safe(args, kwargs):
        return _wavetable_layout(*args, **kwargs)
    _gw_attack.TWO_STAGE_CHAIN = False
    try:
        return _wavetable_layout(*args, **kwargs)
    finally:
        _gw_attack.TWO_STAGE_CHAIN = True


def _write_wavetable(out: bytearray, sid: SidFile, det: Detection,
                     instr_used: int, effects: bool = False,
                     fmt: str = DEFAULT_FORMAT,
                     speed_table: List[tuple] | None = None,
                     multiplier: int = 1,
                     min_notes: Optional[dict] = None,
                     lead: int = 1,
                     entries: Optional[List[tuple]] = None) -> None:
    if entries is None:
        table = speed_table if speed_table is not None else []
        entries, _, _ = _wavetable_layout_guarded(
            sid, det, instr_used, effects, fmt, table, multiplier, min_notes,
            lead)
    out.append(_table_length_byte(len(entries), "wave"))
    out += bytes(left for left, _ in entries)
    out += bytes(right for _, right in entries)

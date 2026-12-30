"""Goattracker v2.34+ .sng file writer (port of GoatClear + GoatSave, h2g.frm).

`GoatTableWave`/`GoatTablePulse` (h2g.frm:132-133) are dead arrays in the
original -- written by GoatClear but never read anywhere -- so they are not
modeled here.
"""
from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import List, Optional, Set, Tuple
from ..detect import (Detection, EFFECT_BIT40_MASK, FILTER_ENABLE_BIT,
                     PITCH_SEQ_AT_PHASE, PITCH_SEQ_SHAPES,
                     NibbleArpPeriod, NIBBLE_ARP_PERIOD_OPCODE_SHAPE,
                     _effect_byte_address, decode_wave_program,
                     TRIANGLE_VIBRATO_GATE, TRIANGLE_VIBRATO_MAX_SHIFT,
                     TRIANGLE_VIBRATO_PEAK, TRIANGLE_VIBRATO_PERIOD,
                     VIBRATO_BOUND_MASK, VIBRATO_BOUND_SHIFT,
                     VIBRATO_SHIFT_MASK, _TRI_COUNTER, _TRI_DIR, _TRI_IDX,
                     pulse_tri_offset)
from ..search import search_file
from ..sidfile import GT_FREQ0, SidFile, find_freq_table

# The package re-exports EVERY name the single-file goatwriter.py held,
# private ones included, so `from h2g.goatwriter import X` and
# `goatwriter.X` keep working unchanged. Patch a function in tests on its
# DEFINING module (goatwriter.<module>.X): a patch on this facade reaches
# no caller (tests/test_goatwriter_package.py enforces it).
from .constants import (_ABS_X_LOAD, _ADJACENT_TABLE_WINDOW, ARP_HEAD_FRAMES,
                        ARP_MAX_STEPS, BEQ, BNE, CLASSIC_TIE_START_SHAPES,
                        CLASSIC_TIE_START_WINDOW, CMD_SETAD, CMD_SETFILTERCTRL,
                        CMD_SETFILTERPTR, CMD_SETFILTERCUTOFF, CMD_SETPULSEPTR, CMD_SETSR,
                        CMD_SETTEMPO, CMD_SETWAVEPTR, CMD_TONEPORTA,
                        CMD_FUNKTEMPO, FUNK_ROW_CALLS, FUNK_SPEED_ENTRY,
                        CMD_VIBRATO, DEFAULT_FORMAT, DRUM_ALT_FALL_STEP, DRUM_DEEPEN_MARGIN,
                        DRUM_MAX_SWEEP_STEPS, DRUM_SPEED, _drum_speed,
                        DRUM_SPEED_PER_FRAME, EFFECT_FIXED_PITCH_MASK,
                        EFFECT_NOTE_ALT_MASK, EFFECT_PER_FRAME,
                        EFFECT_PITCH_SEQ_MASK, EFFECT_SFX_DRUM_MASK,
                        EXPANDING_VIBRATO_COUNTER_AT, EXPANDING_VIBRATO_SHAPES,
                        EXPANDING_VIBRATO_TABLE_AT, FIELD_LEN, FILT_MODULATE,
                        FILT_SET_CUTOFF, FILT_SET_PARAMS, FILT_STOP,
                        FIRSTWAVE_DRUM_INIT, FIRSTWAVE_FREERUN,
                        FIRSTWAVE_GATE_ONLY, FIRSTWAVE_TESTBIT, GATE_ON_NO_WAVE,
                        FIXED_ARP_GATED_INC, FIXED_ARP_PARITY_MASK,
                        FIXED_ARP_RESET_WINDOW, FIXED_ARP_SPLIT_FACTOR,
                        FIXED_ARP_TIE_SHARE, FORMAT_GTS2, FORMAT_GTS5, FORMATS,
                        GATETIMER_LEGATO, GT_DEFAULT_TEMPO_CALLS,
                        GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE, GT_MAX_FILT,
                        GT_MAX_INSTR, GT_MAX_INSTRUMENTS, GT_MAX_PULSE_SPEED,
                        GT_MAX_PULSE_TICKS, GT_MAX_SONGS, GT_MAX_TABLELEN,
                        MAX_TRACK_LEN,
                        GT_MAX_VIB_SHIFT, GT_MIN_TEMPO, GT_REST,
                        GT_TABLES_GTS2, GT_TABLES_GTS5, GT_TEMPO_INSTRUMENT,
                        GT_WAVE_FIRST_CMD, GT_WAVE_JUMP, GT_WAVE_LAST_CMD,
                        GT_WAVE_LAST_DELAY, GT_WAVE_NO_NOTE,
                        HARD_RESTART_FRAMES, HEADER_LEN, ILV_EMPTY_UNION,
                        ILV_ROUTE_NOTHING,
                        ILV_FILTER_ROUTING, _JUMP, LEGATO_TIE_FLAG_STORE_SHAPE,
                        LEGATO_TIE_GATE_SHAPE, MAX_INSTRUMENTS,
                        MAX_REPRESENTABLE_INSTRUMENTS, MAX_ROW_DENOMINATOR,
                        MAX_SANE_SPEED_RELOAD, _NAME_AT,
                        NIBBLE_GATE_MAX_HALVES, NOISE_TICK_FRAMES,
                        _ORDERLIST_REPEAT, _ORDERLIST_TRANSPOSE, OUTER_GATE,
                        OUTER_GATE_PAL, OUTER_GATE_RTS, OUTER_GATE_RTS_ZP,
                        _PACK_FIRSTNOTE, _PACK_FX, _PACK_FXONLY,
                        PACKED_PATTERN_LIMIT, PAL_NTSC_ENTRY,
                        PAL_NTSC_FLAG_LDX, PAL_NTSC_WINDOW, _POINTER_COMMANDS,
                        PULSE_ENTRIES_PER_INSTR, PULSE_RESEED_GATE,
                        _RECORD_LEN, RISE_SHIFT, SFX_DRUM_FRAMES, SFX_DRUM_STAGED,
                        _SONG_MAX_PATTERNS, _SPEED_COMMANDS,
                        SPEED_GATE, SPEED_GATE_IMM, SPEED_GATE_ZP,
                        SPEED_NOTE_RELATIVE, SPEED_RELOAD_STORE,
                        SPEED_TABLE_LOAD, _TABLE_NAMES, TEMPO_DUTY_MAX_CLONE,
                        TEMPO_FASTEST_STEADY, _TRI_INSTR_CELL,
                        VIBRATO_CMP_BIAS, VIBRATO_DELAY,
                        WAVE_ENTRIES_PER_INSTR, WAVE_GATE_BIT, WAVE_JUMP,
                        WAVE_MAX_DELAY, WAVE_NOISE_GATEOFF, WAVE_NOTE_ABS,
                        WAVE_NOTE_BASE, WAVE_NOTE_KEEP, _WAVE_POINTER_COMMANDS,
                        WAVE_SILENT_BASE, WAVE_SILENT_TESTBIT,
                        TESTED_GATE_ON, WAVE_TESTED_GATE_ON_BASE,
                        _WAVE_SPEED_COMMANDS, WAVE_TEST_BIT, WAVECMD_BASE,
                        WAVECMD_PORTADOWN, WAVECMD_PORTAUP, _X_RELOADERS)  # noqa: F401
from .hard_restart import (SINGLE_ROW_HARD_RESTART_TICKS,  # noqa: F401
                           STRIKE_ROWS, _hard_restart_ticks,
                           strike_safe_ticks)
from .instruments import (_build_header, _field_bytes, _instruments_used,
                          _padded_name_bytes, gate_off_firstwave,
                          named_testbit_firstwave, record_envelope,
                          silent_gate_off_firstwave, fetch_gate_firstwave,
                          adopter_firstwave, park_free_running,
                          _PLAIN_ZERO_WAVE_BLOCK, _is_plain_zero_block,
                          _table_length_byte, _write_instruments)  # noqa: F401
from .appending import (append_song, _latched_after, _parse_song,
                        _pattern_plays, _pin_start_instruments, _place_region,
                        _regions, _run_end, _Song, _table_entries, _write_song)  # noqa: F401
from .primitives import (_arp_relative, _counter_gate_call, _first_frame_entry,
                         _first_frame_lead, _fixed_arp_block, fixed_arp_mask,
                         _fixed_pitch_yield_field, _freq_table_note,
                         _gate_calls, _note_freq, _rate_shift, _sfx_note_byte,
                         _second_stage_base, _speed_index, _wave_byte,
                         _wave_hold_byte)  # noqa: F401
from .tempo import (_adjacent_table_bound, derived_group_tempos,
                    effective_frames, file_multiplier, _find_outer_gate,
                    find_song_speeds, _gate_hits, init_song_remap,
                    orderlist_tempo_calls,
                    orderlist_tempo_clocks, _orderlist_tempo_terms,
                    fd_gate_frames, orderlist_tempo_restarts,
                    orderlist_tempo_values,
                    outer_gate_match, outer_gate_skip, pack_subtune,
                    _pal_ntsc_indexed,
                    restarted_gate_calls,
                    recommended_multiplier, SongSpeeds, _speeds_for_reload,
                    step_durations, _A_KEEPING_3, _stage_clears,
                    tempo_command_value, write_funktempo)  # noqa: F401
from .arpeggio import (apply_tempo_duty_edits, ArpPhaseSplit, _countdown,
                       _expand_repeats, _fixed_arp_counter,
                       fixed_arp_counter_base, fixed_arp_counter_gated,
                       frame_counter_base, GatePhase,
                       fixed_arp_duty_entries, fixed_arp_first_fetch,
                       fixed_arp_note_residues, arp_row_residues,
                       fixed_arp_period, FIXED_ARP_VOTE_UNROLLED,
                       fixed_arp_phase_split_plan, fixed_arp_phases,
                       fixed_arp_tie_row_entries, fixed_arp_tie_rows,
                       fixed_arp_unrolled_tracks, ORDERLIST_MAX, _body_rows,
                       fixed_arp_up, gateoff_nibble_arp_budget_pair,
                       gateoff_nibble_arp_entries, _half_cycle, _hold_run,
                       nibble_arp_counter_gated, nibble_arp_counter_test,
                       nibble_arp_entries, nibble_arp_first_fetch,
                       nibble_arp_first_half,
                       nibble_arp_half_calls, nibble_arp_half_cycle,
                       nibble_arp_phases, nibble_arp_up, nibble_gate_byte,
                       nibble_gate_start, _zp_cell_untouched,
                       derived_arp_parities, derived_arp_residues,
                       derived_arp_note_residues,
                       derived_arp_phase_split_plan, _derived_arp_gate,
                       voice_arp_entries, voice_arp_skip_phase,
                       nibble_gate_frames, nibble_gate_note_residues,
                       nibble_gate_row_residues,
                       nibble_gate_phase_split_plan, nibble_gate_phases,
                       nibble_gate_runs, _nibble_gate_shape, _note_phase_split,
                       _orderlist_occurrences, _phase_divergent_repeats,
                       _pitch_seq_advance, _pitch_seq_any_clock,
                       _pitch_seq_calls, _pitch_seq_clock,
                       _pitch_seq_flat_clock, _pitch_seq_rate_read,
                       _pitch_seq_zp_flat_clock, _pitch_seq_outer_flat_clock,
                       _pitch_seq_phase_block, _abs_writers,
                       _init_runs_player_entry,
                       _init_reach, _init_primes_outer, _init_cells, _init_rates,
                       _pitch_seq_rates, PITCH_SEQ_REACH_LIMIT,
                       PITCH_SEQ_INIT_STEPS, _INIT_BRANCHES, _INIT_LOADS,
                       _INIT_STORES, _INIT_COMPARES, _INIT_ALU, _INIT_BRANCH_ON,
                       PITCH_SEQ_ENTRY_REACH, PITCH_SEQ_INIT_SCAN,
                       _init_clears_zp, _ABS_WRITERS,
                       PITCH_SEQ_INIT_WINDOW, PITCH_SEQ_VOICE_EXIT,
                       PITCH_SEQ_ZP_CLEAR, PITCH_SEQ_ZP_FETCH_GUARD,
                       PITCH_SEQ_ZP_GUARD_WINDOW,
                       _pitch_seq_fetched, _pitch_seq_frames_after,
                       pitch_seq_note_phases, pitch_seq_phase_split_plan,
                       pitch_seq_outer_gated, PitchTiePlan,
                       pitch_seq_tie_phases, pitch_seq_tie_plan,
                       pitch_seq_lap_tracks, pitch_seq_records,
                       pitch_tie_starts, carry_copies,
                       _pitch_seq_tie_grid,
                       pitch_seq_phases, PitchSeqClock, _refined_majority,
                       _share, tempo_duty_split_plan, TempoDutySplit,
                       ticked_arp_entries, ticked_nibble_arp_entries,
                       unticked_arp_octave_entry, _walk_note_rows)  # noqa: F401
from .attack import (_counter_gate_restore_call, _fixed_attack_note,
                     fixed_attack_only,
                     _fixed_hold_entries, _note_alternate_note,
                     _two_stage_entries, _two_stage_frames,
                     _two_stage_pitch_seq_entries, _voice_two_stage_entries,
                     _wave_alternate_entries, _wave_block_calls,
                     ALT_FALL_HEADROOM, CHAIN_USED, TWO_STAGE_CHAIN, TWO_STAGE_CHAIN_MAX,
                     ZERO_WAVE_LEAD, _stage_delay_chain, longest_note_calls)  # noqa: F401
from .pulse import (_bounds_record, budget_pulse_phase_commands,
                    build_pulse_phase_table, _chained_phases, _lay_out_pulse,
                    _build_pulse_phase_table_planned,
                    _build_pulse_phase_table, _rest_rows,
                    _build_pulse_phase_table_once, _shed_for_played,
                    _lay_attack_or_plain, _lay_pulse_phase_pass,
                    _lay_pulse_phase_table, _cost, _score, _stalled,
                    _leg_ramps, HOLD, HOLD_THEN, HOLD_WAIT, hold_direction, hold_steps, hold_then, hold_wait, hold_rest, is_hold, resume_phase,
                    packed_pattern_size, pattern_rows, _union_groups,
                    _union_kind, _phase_cycle, _phase_turns,
                    _minority_cycles,
                    _phase_block, _phase_sweep_params, pulse_bounds_sims,
                    _pulse_layout, _pulse_lo_program, record_note_calls, _fine_loop, FINE_LOOP_MAX_ROWS, pulse_phase_sims,
                    _pulse_lo_fold_program, LO_FOLD_MAX_ROWS,
                    _pulse_prog_program, _spread_rows,
                    _pulse_program, pulse_reseed_gated, _pulse_tri_program,
                    _pulse_triangle, _pulse_triangle_wrapped, pulse_usage,
                    PulseBoundsSim, PulsePhaseSim, PulseVoiceCell,
                    _speed_counter, _split_ticks, _tri_speed, _tri_step_delay,
                    _tri_turns, _nearest_ticks, _lattice_legs,
                    STAIR_MIN_FRAMES, STAIR_ENABLED, stair_enabled, _stair_rows, _stair_legs,
                    _tri_call_speed_ratio,
                    track_set_tick_ratios, CLOCK_WINDOW_ROWS, ClockNote,
                    _clock_notes,
                    triangle_start, TriangleStart, _write_pulsetable)  # noqa: F401
from .pulse import (PARITY_B, STAIR_CALLS, STAIR_HEAD, STAIR_MIN_STEP, is_held_stair,
                    is_parity, parity_direction, base_direction,
                    parity_records, resolve_parity, parity_index, held_stairs, _STAIR_ON,
                    stair_costs_records,
                    _held_ramp_rows, _parity_pointer)  # noqa: F401
from .pulse import (SPELLED_SPEED_MIN, _ramp_rows, _setrow, _tri_call_speed,
                    _tri_table_speed)  # noqa: F401
from .pulse import (MIXED_SPEED_MIN_ERR, MIXED_CELL_ROW, _tri_exact_rate,
                    _tri_mixed_rate, _mixed_rows, _mixed_leg, _mixed_legs,
                    _mixed_trials)  # noqa: F401
from .ilv_filter_resume import (RESUME_ENABLED, START_CLONES_ENABLED,  # noqa: F401
                                  resume_plan, _RESUME_RECORD_BYTES,
                                  _RESUME_FILTER_PTR)
from .tri_clock import (clock_classes, CLOCK_BAND, CLOCK_TOLERANCE,
                        extra_programs, MAX_CLOCK_CLASSES,
                        tri_clock_clones, tri_clock_plan, tri_clock_split_plan,
                        tri_swept, TriClockPlan, _tri_split_once)  # noqa: F401
from .filters import (DELTA_FILTER_LOOP, DELTA_LOOP_FRAMES,  # noqa: F401
                      DELTA_LOOP_MAX_PERIOD, FilterLoop, _ORDERLIST_MAX,
                      _call_steps, _delta_deltas, _delta_loop_period,
                      _first_pattern, _gate_ticks, _loop_entry, _loop_rows,
                      _once_through, _voice_fetch_rows, _voice_instruments,
                      delta_filter_loop_plan, delta_record_model,
                      place_filter_loop, start_filter_loop)
from .filters import (_clamp_frames, _clamped_block, _free_running_block,
                      _frame_staircase, STAIRCASE_MAX_FRAMES,
                      _best_sweep_length, _classic_sweep_block, _filter_entries_once,
                      _strike_lag_head, _sweep_rows, _fit_sized_sweeps, _lift_free_sweeps,
                      classic_sweep_calls,
                      free_running_start, _pattern_bytes, _entry_position,
                      _classic_clearing_instruments, _filter_entries,
                      CLASSIC_CLEAR_MULTI_VOICE, VOICE0_CLEAR,
                      classic_voice0_clear_records,
                      _filter_step_per_call, _highest_instrument_referenced,
                      _fractional_period_rows, _fractional_sweep_applies,
                      FRACTIONAL_SWEEP_TOLERANCE,
                      _ilv_clearing_instruments, _ilv_filter_entries,
                      _ilv_filter_passband, ilv_filter_routing_plan, _skipped,
                      _ilv_programs, _ilv_routed_records, _ilv_routing_walk,
                      _ilv_voice_rows, IlvRouting, _ilv_sweep,
                      _ilv_sweep_resolve, _leg_rows, ILV_SWEEP_BUDGET,
                      ilv_start_cutoff_records, _ilv_first_leg,
                      ILV_SWEEP_MAX_STEP, ilv_start_cutoffs, ilv_hold_period,
                      ilv_hold_anchors, _ilv_hold_sweep, _hi_trajectory,
                      ILV_HOLD_ROWS, ILV_HOLD_ENABLED, ILV_HOLD_SHARE,
                      ilv_filter_voices, ilv_filter_voice_mute,
                      ilv_start_cutoff_command_records, _cutoff_rows,
                      strip_start_cutoff_markers, finalize_start_cutoffs,
                      _marker_note, START_CUTOFF_ENABLED,
                      _ilv_first_leg_fractional,
                      _instruments_named_per_voice, _run_length_rows,
                      _sfx_bandpass_block, _sfx_bandpass_exact_block,
                      _sfx_bandpass_prefix_block, _plain_rows_after,
                      sfx_bandpass_plan, SfxBlips, _prefix_share_pool,
                      sfx_drum_hit_lattice, _write_filtertable)  # noqa: F401
from .classic_filter_stop import (apply_stops, classic_filter_stops,
                                    SweepLengths, _stop_row,
                                    voice0_clear_sites)  # noqa: F401
from .exact_step import (DRIFT_FLOOR, EXACT_FRAME_STEP,  # noqa: F401
                         EXACT_STEP_WINDOWS, PHASE_GATE, exact_step_rows,
                         fractional, phase_free, wanted)
from .fetch_restart import (SLOPE_TOLERANCE, TIES, classic_fetch_restarts,  # noqa: F401
                            slope_true, untrue_slope_pointers)
from .filter_priority import (apply_priority, priority_sites,  # noqa: F401
                              voice_loop_descends, _PRIORITY_RECORD_BYTES,
                              _PRIORITY_FILTER_PTR)
from .note_passes import (_attack_hold_pass, _attack_hold_records,
                          _cut_durations, _cut_note_pass,
                          _duration_gate_pass,
                          _entry_instruments, entry_instruments_start,
                          init_entry_start, _track_start,
                          _expanding_vibrato_counter,
                          _expanding_vibrato_gate,
                          _expanding_vibrato_records,
                          _expanding_vibrato_level, _expanding_vibrato_pass,
                          _expanding_vibrato_slots, _expanding_vibrato_wants,
                          _expanding_vibrato_remainder,
                          _expanding_vibrato_loops, EXPANDING_VIBRATO_TIE,
                          expanding_vibrato_split, _expanding_vibrato_setup,
                          _expanding_vibrato_unanimous,
                          _expanding_vibrato_loop_entry,
                          _expanding_vibrato_loop_share,
                          _expanding_vibrato_loop_cost,
                          _expanding_vibrato_loop_swing,
                          EXPANDING_VIBRATO_ABS_SPEEDS,
                          _expanding_vibrato_step, free_note_rows,
                          free_note_skips_two_stage, free_note_variants,
                          declined_free_note_clones, _envelope_flow, flagged_tie_rows,
                          _drop_tie_writes,
                          free_note_wave_start, _held_to_attack,
                          free_note_record_has_attack, free_note_split_rows,
                          free_note_attack_bits,
                          _lapped_tracks, legato_slip_decoy, legato_tie_clones,
                          legato_tie_family, classic_tie_restart_family,
                          clone_number_ceiling, entry_instrument_split,
                          entry_split_has_work, _entry_instrument_split,
                          free_note_has_work, _free_note_variants,
                          _first_named_row, _position_entries,
                          split_bit7_rows,
                          legato_tie_rows, note_bit7_rows,
                          _orderlist_min_transpose, _packed_patterns,
                          _past_table_drum_block,
                          past_table_drum_plan, _pattern_successors,
                          _PhasedKey, _player_interval,
                          _respell_on_clones, _successor_heads,
                          _successor_relatch,
                          _tied_instrument_envelopes, _vibrato_command_pass,
                          REST_EVENT_GATE, REST_GATE_VERIFIED,
                          _wobble_clone,
                          _wide_entry, _depth_mark, strip_depth_marks,
                          _swell_gate_plan, _swell_row_plan,
                          _swell_zero_boundaries, _swell_prefix_steps,
                          _swell_phase_model, SWELL_PHASER,
                          SWELL_PREFIXED)  # noqa: F401
from .swell_phase import (SWELL_TRIANGLE_SHAPE, SWELL_PREFIXES,  # noqa: F401
                          SWELL_PLAN_PERIODS, SWELL_PLAN_TAIL,
                          swell_triangle, triangle_step,
                          player_offsets, _vib_call, goat_offsets,
                          plan_gate)
from .rest_reseed import (_rest_reseed_pattern, _rest_reseed_plan,
                          bounds_rest_pulses, rest_pulse_reseeds,
                          rest_reaches_bounds_reseed)  # noqa: F401
from .release_row import (instrument_release_ticks, release_calls,  # noqa: F401
                          release_row_keyoffs, release_row_plan,
                          release_ticks, _release_walk)
from .drum_pre_onset import (DRUM_RESTORE_REPLACE, DRUM_RESTORE_SPLIT,  # noqa: F401
                            _DRUM_AD, _DRUM_PTR, _DRUM_SR,
                            drum_record_index, free_row, pointed_instruments,
                            write_drum_pre_onset)
from .slide_command import (SLIDE_COMMAND, _SC_DEFAULT_TEMPO,  # noqa: F401
                            _SC_END_PATTERN, _SC_FIRST_CMD, _SC_FIRST_WAVE,
                            _SC_JUMP, _SC_LAPS, _SC_NAME_AT, _SC_ORDER_END,
                            _SC_PORTADOWN, _SC_PROVISIONAL,
                            _SC_QUIET_COMMANDS, _SC_RECORD_LEN, _SC_WAVE_PTR,
                            _sc_is_note, _sc_join, _sc_lapped, _sc_plain_row,
                            _sc_settle, _sc_split, slide_lanes,
                            slide_note_writes, slide_plan, slide_site,
                            slide_table_site, write_slide_commands)
from .slide_tie_row import (SLIDE_TIE_MIN_MULTIPLIER, _ST_DELAY_MAX,  # noqa: F401
                            _ST_KEYON, _ST_RECORD_LEN, _ST_SLIDES, _ST_WAVE_PTR,
                            _st_delay_rows, loop_target, plan_pattern,
                            slide_tie_program, slide_tie_rows)
from .pulse_resync import (RESYNC_ROWS, _RS_FULL, _RS_JUMP, _RS_NAME,  # noqa: F401
                           _RS_PULSE, _RS_RECORD, _RsPlanner, _RsPlay,
                           _RsPrograms, _RsRow, _RsSong, _RsState, _rs_apply,
                           _rs_bounds, _rs_clock, _rs_copy, _rs_cut_unplayed,
                           _rs_entry_rows, _rs_lanes, _rs_loop_unturned,
                           _rs_off, _rs_place, _rs_pointed, _rs_read,
                           _rs_weight, resync_pulse,
    _RS_WRITES, _rs_untouched, _rs_init_run, _rs_cells, _RS_SONG_COPY,
    _rs_init, _rs_other_data, keyoff_places, SHARED_CELL_VERIFIED,
    _rs_tied_cell,
)
from .vibrato_resync import (_VR_DOWN, _VR_NAME, _VR_PITCH, _VR_STBL, _VR_UP,  # noqa: F401
                             _VR_WAIT, _VR_WAVE, _VrPlace, _VrPlanner,
                             _VrPlay, _VrState, _VrSwing, _vr_bound,
                             _vr_busy, _vr_cycle, _vr_join,
                             _vr_ages, _vr_lanes, _vr_loop, _vr_note, _vr_off,
                             _vr_on_grid, _vr_order, _vr_slide_rows,
                             _vr_slides, _vr_speed, _vr_split, _vr_still_ties,
                             _vr_swings, resync_vibrato)
from .vibrato_row_laps import (LAP_REACH_FRAMES, LATER_PASSES,  # noqa: F401
                               _VlSong, _vl_apart, _vl_cut, _vl_loop,
                               _vl_passes, _vl_track, later_passes)
from .vibrato_rows import (_VW_BEAM, _VW_BLOCK, _VW_DATA_ROOM,  # noqa: F401
                           _VW_DELAY, _VW_FIRST_READING, _VW_RECORD_BYTES,
                           _VW_ROW_BYTES, _VwBody, _vw_data_bytes, _vw_holds,
                           _vw_key, _vw_repin,
                           _VW_NO_TRANSPOSE,
                           _VW_FREE, _VW_STBL, _VW_WAVE, _VwEntry, _VwLane,
                           _VwPlan, _VwPlanner, _VwPlay, _VwRow, _VwState,
                           _VwSwing, _vw_as_is, _vw_bound, _vw_fit, _vw_lag,
                           _vw_waits,
                           _vw_lane, _vw_lanes, _vw_loops, _vw_order,
                           _vw_paths, _vw_plays, _vw_program, _vw_recut,
                           _vw_run, _vw_rung, _vw_spare, _vw_spelled,
                           _vw_step, _vw_swing, _vw_track, _vw_unpin, _vw_write,
                           vibrato_by_rows)
from .pre_note_hr import (HR_LEAD_FRAMES, HR_MIN_NOTE_FRAMES,  # noqa: F401
                          delay_rows, find_hr_pair, hr_block, min_note_rows,
                          onset_calls, program_calls, write_pre_note_hr,
                          WAVE_CMD_SETAD, WAVE_CMD_SETSR, _FIRSTWAVE,
                          _ONSET_SHIFT, _PAIR_AD_SR, _PAIR_SR_AD, _walker)
from .rest_wave_restart import (ALTERNATE_BIT, REST_RESTART_DELAY,
                                alternating_records, restart_block,
                                rest_wave_restarts)  # noqa: F401
from .rest_two_stage import (REST_REACH, REST_TWO_STAGE_DELAY,  # noqa: F401
                             TWO_STAGE_BIT, _ENDS, _LEN, _plain_two_stage,
                             rest_reaches_stage_count, rest_two_stages,
                             two_stage_block, two_stage_records)
from .rest_park import (CMD_SETWAVE, REST_PARK_ENV_FULL_PROGRAM,
                        REST_SILENT_WAVE, _hold_sr_to_ad,
                        lagged_instruments, noteless_rows, vibrato_instruments,
                        program_instruments, programmed_instruments,
                        rest_park_pass, rest_park_plan, rest_wave_rows,
                        TwinBody, _plan_with_twins, twin_layout,
                        twin_loops)  # noqa: F401
from .sfx_rest_click import (ENVELOPE_FIRSTWAVE, ENVELOPE_HELD,
                             ENVELOPE_LEAD, ENVELOPE_PARK_WAVE,
                             ENVELOPE_ROW_FRAMES, GT_ENDPATT, INSTR_BYTES,
                             STRAY_ROWS_MAX, STRAY_SHARE,
                             _carries_hit, _effect_byte, _gate_off_firstwave,
                             _restore_row, _sfx_voice_record,
                             _starts_of, click_rests, drop_unreached_rows,
                             entry_notes, sfx_only_patterns,
                             sfx_rest_click_entries,
                             sfx_rest_click_plan)  # noqa: F401
from .sfx_tick_voice import (FALLBACK_NOTE, _ORDER_RESTART, _REPEAT_LO, _rows,
                             _TRANSPOSE_LO, click_pattern, live_spans,
                             plays, sfx_tick_voice_plan, stray_drum_record,
                             tick_entries, tick_rows, _by_position, _edited, _find_program, _over_unplayed, _row_stream,
                             _shared_starts, _unrolled, _walk_track,
                             counter_ticks,
                             envelope_tick_edits, record_rows,
                             sfx_tick_envelope_plan)  # noqa: F401
from .gateoff_attack import (gateoff_block, hold_gateoff_attack,
                             hold_gateoff_attacks, _DELAY_LIMIT,
                             _WAVE_LIMIT, _row_call_count)  # noqa: F401
from .tie_gate import (gate_lost_on_tie, tie_gate_off, _END_PATTERN,
                       _FIRSTWAVE_AT, _GATETIMER_AT, _LEGATO,
                       _MAX_RECORDS)  # noqa: F401
from .sfx_trail_rest import (TRAIL_REST_HELD, _MAX_PATT, _entries, _lap_plays, respell, sfx_trail_rest_plan,
                             trail_rest_rows)  # noqa: F401
from .lo_phase import (PulseLoSim, lo_params, lo_phase_block,  # noqa: F401
                       lo_sims, _STATE, _wrap, _lo_leg_rows, enabled,
                       set_enabled, spelled)
from .lo_phase import set_enabled as set_lo_phase  # noqa: F401
from .lo_fold_phase import (PulseLoFoldSim, is_lo_fold_record,  # noqa: F401
                            lo_fold_params, lo_fold_sims,
                            lo_fold_phase_block, lo_fold_allocate,
                            lo_fold_reps, lo_fold_error, _cluster_plan,
                            _FOLD_STATE, _run, fold_enabled,
                            set_fold_enabled, set_fold_weights,
                            calls_per_tick, lo_fold_grid, _orbit_runs,
                            _even_chunks,
                            _lead_in, lead_in_records)
from .pulse import _lo_fold_laid  # noqa: F401
from .rest_ring import (CHAINS_WITH_NOTE_RISE, CMD_PORTADOWN, CMD_PORTAUP,
                        EVENT_FETCH_SKIP, event_fetch_share,
                        RESTORE_AFTER_CUT, SHARED_SR,
                        _CARRY_OPEN_CUT, _carry_slide, _ring_free,
                        _ring_last_row,
                        _ring_marker, _ring_occurrences, _ring_preds,
                        _ring_slot, _slide_hold_rows, dither_slide,
                        rest_ring_pass)  # noqa: F401
from .note_row_slide import (_TICK_N_EFFECTS, call_slots,  # noqa: F401
                            note_row_commands, note_row_slide_pass,
                            slide_note_rows)
from .filters import (FETCH_HOLD_BACK, _FETCH_TAIL, _FETCH_TAIL_JMP,
                      _FILTER_BLOCK_LEN, _VOICE_LOOP_DOWN, _fetch_hold_pattern,
                      _fetch_hold_plan, free_running_fetch_hold_voice,
                      free_running_fetch_holds)  # noqa: F401
from .vibrato import (CLASSIC_DEPTH_CMP_TRIM, _classic_gate_delay,
                      _classic_gate_refine, _depth_trimmed,
                      _classic_vibrato_entry, _effect_call_list, _effect_calls,
                      _free_gate_calls, _gate_start_call, _step_calls,
                      _gate_target_call, _onset_engine, _gate_reachable,
                      _repitch_after,
                      _table_vibrato_entry, _triangle_rate_shift,
                      _triangle_vibrato_entry,
                      _vibrato_delay, _vibrato_layout)  # noqa: F401
from .drums import (_arp_block, _arp_offsets, _chord_block, _sfx_drum_entries,  # noqa: F401
                    _sfx_drum_pitch_seq_entries)
from .notes import (_drum_steps_safe, _phase_note, _pitch_seq_entries,
                    _pitch_seq_note_byte, _pitch_seq_notes,
                    _pitch_seq_phase_notes, _pitch_seq_phased_entries,
                    _pitch_seq_steps)  # noqa: F401
from .wave_program import (PAIR_ENDS_FRAME, SLIDE_CUT_SHARE,
                           SLIDE_SEMITONE_MAX_CENTS,
                           SLIDE_SEMITONE_SHARE, SUBSEMITONE_SET_STEP,
                           _cut_share, _subsemitone_set_step, _under_grid_step,
                           _set_pitch_rows, _slide_pitch_rows,
                           _gated_slide_chain,
                           _hold_wave_program_entry, _shorten_hold,
                           _slide_goals,
                           _slide_semitones, _wave_program_entries,
                           _wave_program_hold_travels,
                           _wave_program_record_vibrates,
                           _wave_program_travel_entry, _wave_program_travels,
                           _wave_set_note_byte,
                           _wave_tail_wrapped_note_byte)  # noqa: F401
from .wavetable import (DRUM_SWEEP_UNCAP_S1, DRUM_RISE_FIRST_FRAME, DRUM_RISE_STEP_FRAMES, _DRUM_RISE, _TICK_UNCAP_NIBBLE,
                        _DRUM_SWEEP_RISE, _calls_of, _sweep_with_rise,
                        _DRUM_RISE_WORKING_FRAMES, _rise_inside,
                        _alt_drum_sweep, _drum_duration_steps, _drum_entries,
                        _drum_max_steps, _drum_rise_step_calls,
                        _drum_speed_index, _drum_sweep_hold, _drum_tick_noise,
                        _entered_record_block, _loop_of,
                        _noise_tick_frames, _real_unit_frames,
                        _record_row_calls, _record_voice, _rise_speed_index, _frame_rise_entries,
                        _same_wave_stream,
                        _shared_loop_block, _wave_follow,
                        _wavetable_entries, _wavetable_layout,
                        _wavetable_layout_once, _wavetable_layout_guarded,
                        _CHAIN_GUARD_DROP, _record_lengths, chain_is_safe,
                        _write_wavetable)  # noqa: F401
from .skydive import (CARRY_VIBRATO, vibrato_carry, _Assembly, _compress, _high_byte, _lap_restart, _lap_rows,
                      _merge_instrument, _orig_freq, _program_order,
                      GT_FREQ_TABLE, SKYDIVE_MAX_DURATION, SKYDIVE_MAX_SPEED,
                      SKYDIVE_NOOP, SKYDIVE_NOTE_BASE,
                      SKYDIVE_NOTE_ROW_STATE_COMMANDS,
                      SKYDIVE_PERSISTENT_COMMANDS, SKYDIVE_TIE_NEXT_COMMANDS,
                      SKYDIVE_VIBRATO_PEAK, _run_from, share_program_tail,
                      tie_window_phase,
                      anchor_bias, coalesce_holes, compact_wave_tail,
                      instrument_calls, take_from_runs,
                      note_row_column_free, rows_off_the_frame_grid,
                      skydive_calls, skydive_compact_calls,
                      skydive_note_row_calls, skydive_note_row_program,
                      skydive_plan, skydive_program, skydive_records,
                      skydive_row_offset, skydive_speed, skydive_targets,
                      skydive_vibrato_calls, skydive_vibrato_shifts,
                      skydive_writes, SkydivePlan, SkydiveVibrato,
                      triangle_counter, vibrato_phase,
                      window_vibrato)  # noqa: F401
from .note_rise import (_note_rows, NOTE_RISE_MAX_DURATION,
                        NOTE_RISE_MAX_STEP, NOTE_RISE_NOTE_BASE,
                        NOTE_RISE_ROW_TICKS, NOTE_RISE_WRAP, _wrapped,
                        _step_command, _ticks, delays_fit,
                        _rise_pieces, layout_pieces, reclaimable_holes,
                        nearest_value, note_rise_entries, note_rise_placed,
                        note_rise_plan, continuation, _extension_pays,
                        _rise_plan_once, _isolate, _lap_positions, _lap_visits,
                        _release_pins,
                        program_cost, program_entries, row_calls_of,
                        store_lag, store_phase, store_rows, store_values,
                        tail_entries, tail_merges, _tail_key,
                        NOTE_RISE_TAIL_MERGE, TAIL_MERGE_MIN_FREED)  # noqa: F401
from .tri_loop import (  # noqa: F401
    Row, FRAME_CALLS, ROW_FRAMES, ROW_CALLS, PERIOD, LOOP_CALLS, UP_CALLS,
    DOWN_CALLS, _CMD_UP, _CMD_DOWN, _CMD_TONE, _WAVE_UP, _WAVE_DOWN,
    _NO_NOTE, _STBL_AT, _WAVE_AT, _NAME_AT, _ORDER_REPEAT,
    _ORDER_TRANSPOSE, _ORDER_RESTART, folded, loop_offset, loop_rows,
    LOOP_STARTS, entry_program, tie_row_offset, tail_steps, _reached,
    compact, counter_base, _order_plays, _LoopSong, _program_calls,
    triangle_loop, loop_reserve, _loop_pass)
from .counter_fall import (_pattern_positions, _Segment, _setup, _visits,
                            _walk, ALTERNATION_LEVELS, ALTERNATION_MIN_DIPS,
                            ALTERNATION_ROWS, ALTERNATION_UNROLL,
                            AltRow, alternation_asks, alternation_dips,
                            alternation_loop, alternation_rows,
                            COUNTER_FALL_DRUM, COUNTER_FALL_EXCLUDED,
                            COUNTER_FALL_HALF, drum_counter_voice,
                            drum_records, drum_stops,
                            COUNTER_FALL_MAX_SIZE, COUNTER_FALL_WRAP,
                            CounterFallPlan, counter_fall_entries,
                            counter_fall_plan, counter_fall_records,
                            fall_stores, nearest_level, quantize_levels,
                            record_threshold, row_falls, step_command,
                            unroll_fall_repeats, unroll_repeats,
                            WAVECMD_TIE)  # noqa: F401
from .stored_fall import (STORED_FALL_MAX_DOWN, STORED_FALL_MODAL_SHARE,
                          stored_fall_offsets)  # noqa: F401
from .drum_fall import (DRUM_FALL_EXCLUDED, DRUM_FALL_FLOOR,
                        DRUM_FALL_ROW_FRAMES, DRUM_GATE_HEAD_NOTE,
                        DRUM_GATE_ONLY_BITS, SHORT_HEAD, SHORT_HEAD_ROW_CALLS,
                        DrumFallPlan, drum_fall_plan, drum_fall_records,
                        drum_gate_records, fall_steps,
                        short_head_patterns)  # noqa: F401
from .drum_long import (DRUM_LONG_EXCLUDED, GT_END_PATTERN, HOLD_EXTRA,  # noqa: F401
                        LONG_FALL_QUARTERS, MIN_UNITS, OWN_SWEEP_WINDOW,
                        DrumLongPlan, _long_fall, drum_long_plan,
                        drum_long_records, own_sweep)
from .frame_fall import (CMD_PORTAUP, CMD_PORTADOWN, FIRST_WAVE_BYTE,  # noqa: F401
                         PLAIN_RIGHT, FrameFallPlan, _fall_high_byte, _plain_wave,
                         frame_fall_plan, frame_fall_records,
                         past_table_instruments)
from .held_stair import (MAX_NULLS, NoRoom, Row, SYM_DOWN, SYM_NULL,  # noqa: F401
                         SYM_STEP, SYM_TURN, SYM_UP, _NO_LOOP_CALLS,
                         _NOTE_BELOW, _calls, _said, _spread, _turns, _wave_at,
                         directions, fit_program, held_loop, held_program,
                         lay_out, loop_fits, merge_tails, notes_said,
                         null_state, split_run, swing_call, unwind)
from .drum_held import (HELD_GATES, LOOP_VARIANT_ROWS, OVERLAY,  # noqa: F401
                        PATTERN_RESERVE, VARIANT_ROWS, ZERO_FILL,
                        DrumHeldPlan, _INDEXED_REACH, _ZP_INDEXED,
                        _ZP_WRITERS, _abs_outer_start, _apply, _drum_records,
                        _group, _shape, _zp_outer_start, drum_held_plan,
                        held_clock, held_rows, is_held, is_loop, literal_runs,
                        overlay_key, variant, variant_rows, withheld_calls)
from .lfo_wave import (LFO_END, LFO_HOLD, LFO_MAX_READS, LFO_SIGN,  # noqa: F401
                       LFO_SPEED_RELATIVE, LfoPhase, _byte, _note_walk,
                       _program, _spell, _step, _walk_reads, cycle_row,
                       lfo_phase_pointers, lfo_phases, lfo_record,
                       lfo_wave_entries, usable_phases)
from .counter_fall_laps import (alternation_note_rows, ALTERNATION_FINAL_HOLD,
                                ALTERNATION_HOLD_ROWS,
                                ALTERNATION_LATER_LAPS, fall_size,
                                hold_program, hold_rows, STILL_ROWS,
                                still_loop, tie_first)  # noqa: F401
from .rise_stair import (_written_out, RISE_TAIL, RISE_TAIL_PAST_TABLE,
                         RiseLookup, rise_lookup, rise_tail_note,
                         _carry_top, _played_rows, DELAYED_FALL,
                         DELAYED_FALL_KIND, delayed_fall_delays,
                         delayed_stair_steps, DelayedFall, find_delayed_fall,
                         RISE_BLOCK_INCREMENTS,
                         RISE_ONLY_STAIR, RISE_STAIR_SPEED, RISE_STEP_MASK,
                         RiseBlock, rise_arp_records, rise_block,
                         rise_counter_base, rise_only_records,
                         rise_only_stair_records, rise_stair_plan,
                         stair_kinds, stair_steps, step_rows,
                         zero_speed_index)  # noqa: F401
from .call_phase import (best_startup, default_startup_calls, entry_gate,
                         gate_frames, INIT_WINDOW, jmp_gate, jmp_gate_ticks,
                         _JMP_GATE_ENTRY_WINDOW, _JMP_GATE_FETCH,
                         _JMP_GATE_FETCH_WINDOW, _LDX_LENGTHS,
                         nibble_gate_step_lead, _new_song_test,
                         default_onset_position, ONSET_CALL,
                         onset_mismatches, onset_position,
                         onset_position_scope, play_entry,
                         PLAY_ENTRY_JMPS, startup_horizon, startup_phase,
                         STARTUP_RESET_CALLS, StartupPhase,
                         GATE_OFF_FIRSTWAVE, zp_entry_gate,
                         SUBTUNE_DISPATCH, subtune_zero_entry,
                         zp_speed_first_fetch, first_row_deltas,
                         jmp_gate_cells, _FIRST_ROW_FETCHES,
                         primed_gate_byte, PRIMED_GATE_BYTE,
                         _JMP_GATE_FETCH_FAR_WINDOW, _JMP_GATE_PRESCALER,
                         _fetch_names_the_cells,
                         _prescaled_new_song_test)  # noqa: F401
from .wave_eor import (_hold, _is_drum, _plays, _record_effect, _row_tempos,
                       carry_split_edits, eor_records, EorPhase, GT_KEYON,
                       NO_TOGGLE, note_parities, WAVE_EOR_ARP_BIT,
                       WAVE_EOR_DRUM_BIT, WAVE_EOR_EFFECT_BIT,
                       wave_eor_block, wave_eor_note_residues,
                       wave_eor_split_plan, _event_rows, _gate_valid,
                       clock_residue, EorLibrary, eor_library, GATE_FAMILIES,
                       gate_phase, gate_restart_rows, gate_tick,
                       node_frames, EOR_STOP_PROGRAM, eor_ring_instruments,
                       eor_stop_pass, CONTINUOUS_COMMANDS,
                       CMD_DONOTHING, DETOUR_FRAMES, eor_skip_detours,
                       has_skip_rows, program_waves, ring0_waves,
                       skip_clock, _effect_runs_into, _orderlist_edges,
                       _leading_rests)  # noqa: F401
from .dead_blocks import (DeadBlocks, dead_records, named_records, plan_dead_blocks,
                          reached_rows, remap_rows, remap_setwaveptr,
                          setwaveptr_operands, WAVE_SETPTR,
                          _targets)  # noqa: F401
from .shared_blocks import (SharedBlocks, plan_shared_blocks)  # noqa: F401
from .zero_wave_tail import (EFFECT_TWO_STAGE_MASK, _played_patterns,  # noqa: F401
                             silent_zero_tails, song_keeps_wave_delay)
from .phase_thin import (FAR, _allocate, _curve,  # noqa: F401
                         _dist, _plain, note_span, thin_plan)
from .pulse_carry import (FALLING, MAX_RUN, _choose, _cycle,  # noqa: F401
                          _decide, _fit, _Note, _Play, _read_plays,
                          _running_loop_rows, _serve, _sim_at, _Sweep,
                          _Voices, _write, lay_running_loops)
from .pulse_carry_stair import (READ_BACK_SECONDS, Stair,  # noqa: F401
                                _play, _voice_rows, lay_stair_loops,
                                stair_rows)
from .pulse_carry_stair import _notes  # noqa: F401
from .pulse_dwell import (GT_MAX_PATTERN_ROWS, MODULATION_MAX,  # noqa: F401
                          MODULATION_MIN, PULSE_DWELL_SECONDS, Clock, Entry,
                          Loop, _apart, _Block, _blocks_of, _choose_blocks,
                          _cut_lap, _cuts_of, _enter, _first_lap_again,
                          _lap_of, _lap_voice,
                          _plan_voice, _read_voice, _Row, _rows_of,
                          _say_laps, _share_widths, _song_of, _tick_of,
                          _Voice, _ways_of,
                          lay_dwelling_loops, lay_loop, loop_calls, step_calls)
from .pulse_dwell_laps import (BUYS, OUTSIDE, PRICES,  # noqa: F401
                               STATES, STRETCHES, UNHEARD, WAYS, WIDTHS,
                               LapVoice, Parse, Tick, _so_far, _Way, _way,
                               carry_laps, fill_laps, price_laps)
from .pulse_dwell_said import Said, say_lap  # noqa: F401
from .pulse_dwell_cover import (Ask, Cover, clone_notes,  # noqa: F401
                                cover_table, name_rows, tie_rows,
                                _asking_rows, _build, _COVERED,
                                _holds_note, _StringTable)
from .drum_two_row import (TwoRowReading, read_two_row,  # noqa: F401
                           ring_two_row_drums, ringing_program,
                           _LONGEST, _NO_CHANGE)
from .drum_note_fall import (FALL_MIN_CALLS, drum_note_falls,  # noqa: F401
                             fall_loop, held_drum_loop, note_asks, _drum_of,
                             _FallAsk, _FallDrum, _frame_rows, _NF_ALTERNATES,
                             _NF_KEEP, _NF_NAME, _NF_STEP, _NF_WAVE,
                             _rows_reached)
from .drum_frame_fall import (FallPlan, drum_frame_falls,  # noqa: F401
                              fall_length, fall_plan, own_calls, _ff_head,
                              _ff_hold, _FF_NAME, _FF_SILENT, _FF_STEP,
                              _FF_WAVE)
from .drum_tick_fall import (drum_tick_falls, held_alternations,  # noqa: F401
                             tick_fall_block, tick_fall_loop, _dead_from,
                             _own_fall, _row_calls, _run_of, _TF_BLOCK,
                             _TF_NAME, _TF_OTHERS, _TF_STEP, _TF_WAVE,
                             _no_fall, _tick_falls, lane_ends, rest_fall_rows)
from .gate_lattice import (_laid, _length, _LONG, arp_halves,  # noqa: F401
                           first_rises, NAME_OF_RECORD, note_program,
                           pass_grid, share_loops, tick_on_grid,
                           widen_programs)
from .late_start import (_LS_NAME, _LS_WAVE, _runs_program,  # noqa: F401
                         short_opening,
                         start_programs_late)
from .gate_held_effects import (_gh_clock, _GH_DOWN, _GH_FALL,  # noqa: F401
                             _gh_goal, _GH_KEEP, _GH_LAST_UP, _GH_NAME,
                             _GH_NOISE, _GH_OCTAVE, _gh_octave, _gh_one_loop,
                             _gh_opens, _GH_OTHERS, _gh_records, _gh_rows,
                             _gh_runs, _gh_spelled, _GH_STEP, _GH_STOP,
                             _gh_trimmed, _gh_turns, _GH_UNIT, _GH_UP,
                             _GH_WAVE, _gh_whole_steps, _gh_wrong, _GhAsk,
                             _GhClock, _GhLaid, _GhNote, _GhPass, _GhRecord,
                             _GhRunning, _GhVoice, GATE_HELD_MIN_CALLS,
                             hold_gated_effects, octave_loop, octave_loops)
from .tie_landing import (_AD, _GATETIMER, _SR, _WAVE,  # noqa: F401
                          _legato_firstwave, strike_landings)
from .lo_run import (LEAD, LoRunSim, MOST_LAPS, RunLoop,  # noqa: F401
                     RunReading, Span, lattice, lay_lo_run, read_lo_run,
                     run_sims, _best, _lay, _loops, _off, _plan, _read_notes,
                     _run_score, _share_room, _shut_notes, _write_run)
from .voice_vib import (VoiceVibrato, VoiceVibratoRun,  # noqa: F401
                        read_voice_vibrato, _VOICE_VIB)
from .slow_step import (lay_slow_steps, slow_steps, SlowStep,  # noqa: F401
                        _note_zeroes_wait, _step_loop, _sung, _Sung, _TRI_WAIT)
from .pulse_dwell_ticks import (_join, ANCHORS, DwellReading,  # noqa: F401
                                Lead,
                                STILL, StepLoop, TickRow, Track, Use,
                                _CMD_SETTEMPO, _RECORD_PULSE, _RECORD_VIBRATO,
                                _carried_rows,
                                _dwell_song, _entry_key, _free_rows, _furthest,
                                _keep_low_nibble, _miss, _Order,
                                _orderlist, _packs,
                                _Program, _reach, _reset_rows, _runs, _signed,
                                _silent_twins, _slope, choose, dwell_song,
                                entry_uses, fit_table, lay_leads, loop_shape,
                                plan_rows, read_dwell, read_track, replan,
                                spread, walk_group, _FAR, _sounding,
                                _tail_voices)
from .pulse_dwell_tail import (TAIL_STATES, Piece, State,  # noqa: F401
                               TailVoice, _WIDTH_RANGE,
                               _is_note, _stands, _tail_play, _TableRun,
                               tail_orders)
from .pulse_lap import (CIA_HZ, LapPlan, VBI_HZ,  # noqa: F401
                        lay_spare_laps, read_lap_plans, window_rows)
from .pulse_recut import (Body, CutVoice, LAP_REACH_SECONDS,  # noqa: F401
                          LAP_REACH_TICKS, _Laps, _order_entries,
                          _split_passes, _track, fold_patterns, lap_distance,
                          lay_recut_laps, read_lap_widths)
from .build import (_arp_phase_distinct, _block_is_steady, _build_sng,
                    _build_sng_split, _heard_splits, _RetryDeadBlocks,
                    _note_split_displaces, _RetrySplit, build_sng,
                    _phase_locked_ties, _pulse_sweeps, _record_numbers,
                    _restart_heard, _resolve_arp_pointers,
                    _rewrite_orderlists,
                    _TIE_BLOCK_KINDS, _block_residue_of,
                    _tie_block_source, _tie_blocks_wanted,
                    _tie_phase_verdicts)  # noqa: F401
from .note_pitch_split import (ENABLED, MAJOR, MIN_PLAYS,  # noqa: F401
                              MIN_SHARE, NotePitch, _same_shape,
                              _transposes, _TRANSPOSE_ZERO, note_classes,
                              note_pitch_split_plan, note_residues)
from .drum_unit import (clock_cells, drum_first_units,  # noqa: F401
                        fetch_frames)
from .vibrato_speed import (_vibrato_first_row, exact_speed,  # noqa: F401
                            exact_speed_pass)
from .row_gatetimer import (_RG_CHANNEL_TEMPO, _RG_FIRST_CALLS,  # noqa: F401
                            _RG_FUNK_STATES, _rg_calls, _rg_lane,
                            _rg_split_plays, _rg_ticks, _RgPlace, _RgSong,
                            fit_row_gatetimers, held_calls, HeldColumn)
from .row_schedule import (FOLD_FOR_ROOM,  # noqa: F401
                           _Declined, _expanded, _fits, _halves, _hold_vibrato,
                           _fold_plays,
                           _plan_subtune, _records_in_force, _ROW_CALL_CAP,
                           _ROW_GATETIMER,
                           _ROW_MAX_CALLS, _ROW_MIN_CALLS, _sched_orders,
                           _sched_loops_out_of_step, _sched_written_out,
                           _speaking_blanks, _tempos_with_debt, _tie_delays,
                           _delay_behind, _struck_again, _timer_columns,
                           _VIBRATO_AT, _vibrato_of, _with_tempos,
                           _hr_delay, _player_gaps, _retimed_hr, _sched_lanes,
                           gate_rows, schedule_rows)
from .tie_vibrato import (_TIE_TEST_WINDOW, _TieNote,  # noqa: F401
                          _tv_calls, _tv_plays, tie_keeps_age,
                          tie_onset, tie_vibrato_delays)
# Last: this module reads the finished song through `instrument_drop`, which
# imports names from this package, so they must exist before it loads.
from .triangle_swing import (_fall_notes, _is_plain, _swing_hold, _swing_notes,  # noqa: F401
                             _Table, _fit_partly, _record_depth, _swing_frames,
                             _track_rows, _wave_reach, TS_DELAY_AT, TS_DOWN,
                             TS_NAME_AT, TS_PERIOD, TS_PLAIN_ROWS,
                             TS_ROW_COMMANDS, TS_STBL_AT, TS_UP, TS_VIBRATO,
                             TS_WAVE_AT, SwingRow, fall_program,
                             fitted_fall, fold,
                             swing_entry, swing_head, swing_loop,
                             triangle_swing_pass)
from .gate_ticks import (_GK_DOWN, _GK_NAME, _GK_PITCH, _GK_UP,  # noqa: F401
                         _GK_VIB, _GK_VIB_DELAY, _GK_WAVE, _GkLane, _GkNote,
                         _GkSlide, _GkSlides, _GkSwing, _GkTable, _gk_events,
                         _gk_hold, _gk_is_note, _gk_key, _gk_lane, _gk_slides,
                         _gk_swings, _gk_track, _gk_write,
                         gate_tick_programs, wave_changes)
from .call_pitch import (_CP_FALL_STEP, _CP_GRID, _CP_LEAD, _CP_NAME,  # noqa: F401
                         _CP_NO_TRANSPOSE, _CP_PITCH_BITS, _CP_SEMITONE,
                         _CP_SHIFTS, _CP_VIB, _CP_VIB_DELAY, _CP_WAVE,
                         _CpLaid, _CpLead, _CpNote, _CpPass, _CpPlayer,
                         _CpSwing, _CpTable, _cp_at, _cp_choose, _cp_cycle,
                         _cp_elsewhere, _cp_falls, _cp_group, _cp_lay,
                         _cp_lay_notes, _cp_leads, _cp_miss, _cp_names,
                         _cp_notes, _cp_passes, _cp_plain, _cp_programs,
                         _cp_size, _cp_stand_in, _cp_step, _cp_swings,
                         _cp_track, _cp_unreached, _cp_write, pitch_by_call)

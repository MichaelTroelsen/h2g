"""End-to-end .sid -> .sng conversion (port of loadfile()'s FindEnd block)."""
from __future__ import annotations

import copy
import sys
from functools import partial
from typing import Callable, List, Optional

from .detect import (Detection, PlayerView, detect, player_view,
                     wave_program_has_jump as _wave_program_has_jump,
                     wave_program_set_stores_wave as _wave_program_set_stores,
                     rest_wave_rewrite_records, wave_program_rest_bypass,
                     pulse_fetch_skips_sweep)
from .goatwriter import call_phase as _call_phase
from .goatwriter import arpeggio as _gw_arpeggio
from .goatwriter import filters as _gw_filters
from .goatwriter import drum_unit as _gw_drum_unit
from .goatwriter import note_passes as _gw_note_passes
from .goatwriter import pulse as _gw_pulse_stair
from .goatwriter import wave_eor as _gw_wave_eor
from .goatwriter import skydive as _gw_skydive
from .goatwriter import (DEFAULT_FORMAT, FORMAT_GTS2, FORMATS, GT_MIN_TEMPO,
                         SFX_DRUM_STAGED,
                         TEMPO_FASTEST_STEADY,
                         append_song, build_sng, derived_group_tempos,
                         file_multiplier, orderlist_tempo_calls,
                         orderlist_tempo_clocks, orderlist_tempo_restarts,
                         orderlist_tempo_values,
                         write_funktempo,
                         outer_gate_skip, pulse_phase_sims, set_lo_phase, lo_sims,
                         set_fold_enabled, set_fold_weights, lo_fold_sims,
                         pulse_bounds_sims, pulse_reseed_gated,
                         triangle_start,
                         build_pulse_phase_table, held_stairs, STAIR_HEAD,
                         parity_direction, parity_index,
                         parity_records, stair_costs_records,
                         pulse_usage, resolve_parity, _instruments_used, find_song_speeds, effective_frames,
                         step_durations,
                         HEADER_LEN, startup_phase, pack_subtune,
                         GT_TEMPO_INSTRUMENT,
                         first_row_deltas,
                         _parse_song, GT_MAX_TABLELEN)
from .goatwriter.pulse import (
    build_pulse_phase_table as _build_stair_table)
from .patterns import (DEFAULT_TRACK, GT_COMMAND_FLOOR, GT_DEFAULT_ROWS,
                       ConversionAbort, build_speed_table,
                       scale_portamento_data, command_floor,
                       convert_patterns, apply_tempo, apply_tempos, regrid_tempos,
                       regrid_phase_tempos, first_rows_tempos,
                       cmdtable_frames_per_row,
                       min_played_notes, median_played_durations, played_note_weights,
                       played_duration_histograms,
                       pattern_references, drop_unplayed_patterns,
                       referenced_patterns, reindex_tracks,
                       collect_pulse_phases, apply_pulse_phase,
                       inherit_free_rows, inherit_event_rows, IlvArps,
                       PULSE_TIE_HOLD_ROWS, PULSE_TIE_HOLD_RESERVE,
                       PULSE_PHASE_WINDOW_SECONDS, MAX_PATTERNS)
from .goatwriter.phase_thin import note_span, thin_plan
from .goatwriter.pulse_carry import lay_running_loops
from .goatwriter.pulse_carry_stair import lay_stair_loops
from .goatwriter.call_phase import (ONSET_CALL, STARTUP_RESET_CALLS,
                                    default_startup_calls)
from .goatwriter.pulse_dwell import PULSE_DWELL_SECONDS, lay_dwelling_loops
from .goatwriter.pulse_dwell_ticks import dwell_song, read_dwell
from .goatwriter.lo_run import lay_lo_run, read_lo_run
from .goatwriter.drum_two_row import read_two_row, ring_two_row_drums
from .goatwriter.tie_landing import strike_landings
from .goatwriter.tie_vibrato import tie_onset as _tie_onset, tie_vibrato_delays
from .goatwriter.drum_frame_fall import drum_frame_falls
from .goatwriter.drum_note_fall import drum_note_falls
from .goatwriter.gate_lattice import first_rises
from .goatwriter.late_start import start_programs_late
from .goatwriter.gate_held_effects import hold_gated_effects
from .goatwriter.slow_step import lay_slow_steps
from .goatwriter.pulse_lap import (lay_spare_laps, read_lap_plans,
                                   window_rows)
from .goatwriter.pulse_recut import (LAP_REACH_TICKS, lay_recut_laps,
                                     read_lap_widths)
from .ilv_arp_default import ilv_default_arps
from .master_fade import (park_end_wave as _mf_park_wave,
                          park_end_volume as _mf_park_end,
                          fetch_places as _mf_places,
                          written_positions as _mf_written)
from .cmd_chord import find_cmd_chord, chord_note_cycles, record_intro
from .goatwriter.triangle_swing import triangle_swing_pass
from .instrument_drop import (
    add_startup_tempo,
    drop_unnamed_instruments as drop_unnamed_instruments_from, onset_rows)
from .funk_gatetimers import (LONGER_ROW_PATTERN_RESERVE,
                              split_funk_gatetimers)
from .pitch_lead import lead_ties
from .unison_vibrato import chorus_doubled_notes
from .goatwriter.tri_loop import loop_reserve
from .goatwriter.lo_fold_phase import lead_in_records
from .pre_note_wave import apply_pre_note_waves, every_subtune, start_waves
from .goatwriter.tri_loop import triangle_loop as _triangle_loop_pass
from .vibrato_hold import hold_classic_vibrato, keyed_records
from .goatwriter.row_gatetimer import fit_row_gatetimers as _fit_row_gatetimers
from .goatwriter.row_schedule import schedule_rows as _schedule_rows
from .goatwriter.slide_tie_row import slide_tie_rows as _slide_tie_rows
from .goatwriter.pulse_resync import keyoff_places as _keyoff_places
from .goatwriter.pulse_resync import resync_pulse as _pulse_resync_pass
from .goatwriter.vibrato_resync import resync_vibrato as _vibrato_resync_pass
from .goatwriter.vibrato_rows import vibrato_by_rows as _vibrato_rows_pass
from .goatwriter.call_pitch import pitch_by_call as _pitch_by_call
from .goatwriter.gate_ticks import gate_tick_programs
from .vibrato_long_patterns import packed_waves
from .vibrato_phase import (RESERVE_VERIFIED, continue_stalls,
                            exact_speeds_after, fd_clock_patches,
                            effective_gate_skip, lay_tie_chains,
                            phase_classic_vibrato,
                            share_programs, wave_rows,
                            record_count as _phase_record_count)
from .prev_class_firstwave import prev_class_firstwave as _prev_class_firstwave
from .goatwriter.gateoff_attack import (
    hold_gateoff_attacks as _hold_gateoff_attacks)
from .goatwriter.tie_gate import tie_gate_off as _tie_gate_off
from .rest_late_keyoff import rest_late_keyoff as _rest_late_keyoff
from .goatwriter.release_row import (
    release_calls as _release_calls,
    release_row_keyoffs as _release_row_keyoffs)
from .goatwriter.hard_restart import _hard_restart_ticks
from .goatwriter.pre_note_hr import (
    find_hr_pair as _find_hr_pair,
    write_pre_note_hr as _pre_note_hr_pass)
from .goatwriter.drum_pre_onset import (
    write_drum_pre_onset as _drum_pre_onset_pass)
from .pass_fill import fill_passes, trim_fill
from .regrid_passes import pass_tracks, write_regrid_passes
from .goatwriter.slide_command import (
    write_slide_commands as _slide_command_pass)
from . import past_table_wave as _past_table_wave
from .past_table_vibrato import lay_past_table_vibrato
from .past_table_wave import pin_past_table_wave_notes, wave_rows_short
from .sidfile import SidFile, load_sid
from .stored_wave import stored_wave_copies
from .transpose_exempt import exempt_records
from .tracks import (apply_initial_instruments, convert_tracks,
                     exempt_transpose_copies,
                     ensure_playable_orderlists, fold_transposes,
                     silence_pre_instrument_notes,
                     instrument_row_calls, instrument_voices,
                     instrument_transposes, rest_entry_records,
                     legalise_restarts)

Logger = Callable[[str], None]


class UnsupportedSidError(Exception):
    pass


# Share of orderlist entries that may name a pattern the file does not have
# before the whole detection is judged unsound rather than merely lossy.
#
# Chosen from the corpus, not picked round: the two files whose signature match
# is a false positive sit at 89% and 100% dangling, and the worst *legitimate*
# file -- Mega Apocalypse, real music carrying many phantom subtunes -- sits at
# 46%. Anything in between separates them; 2/3 leaves a 20-point margin on the
# tunes that must keep converting and a 23-point margin on the ones that must
# not.
MAX_DANGLING_SHARE = 2 / 3


def _tables_readable(det: Detection) -> bool:
    """True if detection found tables that actually name patterns.

    `can_convert` only says all four bases were located; a player whose table
    operands are placeholders until init patches them locates bases fine and
    then reads no patterns at all.
    """
    return det.can_convert and det.pattern_used > 0


def _detect_tables(sid: SidFile, log: Logger, engine: int = 0):
    """(image, detection), re-reading the file with init's writes if needed.

    The re-read is a strict fallback: a file whose operands already name real
    tables is returned untouched, so applying init writes can rescue a file
    that reads nothing but can never disturb one that reads correctly. Only
    the winning attempt's log lines are emitted, so the output shows one
    SEARCHING block either way.
    """
    lines: List[str] = []
    det = detect(sid, lines.append, engine)
    if not _tables_readable(det):
        staged = sid.with_init_writes()
        if staged is not None:
            staged_lines: List[str] = []
            staged_det = detect(staged, staged_lines.append, engine)
            if _tables_readable(staged_det):
                for line in staged_lines:
                    log(line)
                log("Table pointers..........: written by init, re-read after applying them")
                return staged, staged_det
    for line in lines:
        log(line)
    return sid, det


def check_detection_sound(tracks, pattern_used: int, log: Logger,
                          floor: int = GT_COMMAND_FLOOR) -> None:
    """Reject a detection whose orderlists mostly name patterns that don't exist.

    A signature can match code that is not the tune's player -- One on One's
    match yields three "orderlist" pointers into nibble-packed sample data, and
    ACE 2's first orderlist byte is already a restart command. Every downstream
    guard then behaves correctly on garbage and produces a structurally valid,
    musically empty .sng: a failure that reads as a success.

    Individually bad references are normal and must not trip this (phantom
    subtunes alone account for up to 46% of a real file's references). Only the
    proportion across the whole file distinguishes the two.
    """
    if not tracks:
        log("*** NO SUBTUNE PLAYS ANY EXISTING PATTERN ***")
        raise UnsupportedSidError("NO PLAYABLE SUBTUNE, CAN'T CONVERT")

    refs = pattern_references(tracks, floor)
    dangling = [r for r in refs if r > pattern_used]
    if not refs or len(dangling) / len(refs) > MAX_DANGLING_SHARE:
        share = f"{100 * len(dangling) // len(refs)}%" if refs else "no"
        log(f"*** {share} OF ORDERLIST ENTRIES NAME PATTERNS THAT DO NOT EXIST ***")
        raise UnsupportedSidError(
            "ORDERLISTS DO NOT MATCH THE PATTERN TABLE, DETECTION IS UNSOUND")


def _derived_multiplier(sid: SidFile, det: Detection, skip_gate: bool) -> int:
    """The `gt2reloc -S` factor this tune will be packed at.

    Derived the way the PACKER derives it, which is the point: the harness
    computes the pack factor for itself (`fidelity._skip_gate_multiplier`
    re-runs `find_song_speeds` / `recommended_multiplier`), so a conversion
    that leaves its own `multiplier` at 1 does not thereby get packed at -S1 --
    it gets packed at -S{M} with every per-call rate written for -S1. Slide
    steps, drum sweeps, wavetable delays and the pulse programs are all divided
    by this number at the point they are encoded, so a wrong value here is
    silent and total.

    That is exactly what `tempo != "auto"` used to do: `multiplier` was
    assigned only on the fully-derived path, so forcing a tempo left every rate
    at the -S1 scaling while the file was still packed at its real factor. It
    read as the probe breaking rather than the hypothesis -- a forced-tempo
    A/B of Skate or Die intro measured melody 0.0%.

    Falls back to 1 on any failure, which is the same answer the caller used to
    hardcode, so a file whose speeds cannot be read is no worse off than before.
    """
    try:
        speeds = find_song_speeds(sid, det)
        return file_multiplier(sid, speeds, skip_gate)
    except Exception:                                          # noqa: BLE001
        return 1


def regrid_deficits(speeds, values: List[int], skip_gate: bool,
                    multiplier: int, floored: bool = False) -> List[float]:
    """Per subtune, the FRAMES per row `regrid_tempos` must make up, or 0.0.

    Only where `effective_frames` DECLINED the exact row and the subtune's
    tempo is that declined row -- if it was encodable, the tempo already
    carries it and compensating again would double-count.

    **UNITS.** `exact` and `eff` are frames per row; `values` are CALLS (the
    CMD_SETTEMPO value, frames * multiplier); `regrid_tempos` wants frames and
    multiplies by `multiplier` itself. Through v0.5.511 this compared `eff`
    with `values[k]` directly, which is the same number only at -S1 -- so no
    multispeed file could ever be reached, whatever `--regrid` said. Star_Paws
    is the file that found it: its subtune 0 reads 256/127 frames (a two-frame
    speed gate under `DEC $B712 / BPL / LDA #$7F / STA $B712 / JMP $B06B`,
    which freezes the speed counter one frame in 128), encoded as 2 frames =
    tempo 4 at -S2, and `2.0 != 4.0` declined it. Ours ran one frame in 128
    fast, `drift` -7.81 per 1000, 71 frames ahead by 180 s -- read on the
    8-frame drum grid of voices 2 and 3 as attacks landing "3 frames late",
    the -5 aliased by nearest-neighbour pairing.
    """
    deficits = []
    for k in range(len(values)):
        exact = speeds.exact_row(k) if speeds is not None else None
        eff = effective_frames(speeds, k, skip_gate)
        if exact is None or eff is None:
            deficits.append(0.0)
            continue
        want = float(eff) * multiplier
        if want == float(values[k]):
            deficits.append(max(0.0, float(exact) - float(eff)))
        elif (floored and values[k] >= 3 and int(want) == values[k]
                and getattr(eff, "denominator", 1) > 1):
            # `regrid_floored`: an EXACT row whose denominator does not divide
            # the file's multiplier. `tempo_command_value` floors it to whole
            # calls (Knucklebusters_3: 17/8 frames = 6.375 calls at -S3,
            # emitted as 6); the tempo carries the whole calls, the rest is
            # the debt. Per song: measured on the four shipped `regrid` files
            # it moves (Auf_Wiedersehen_Monty, Delta, Star_Paws, Wiz) it is
            # not a uniform gain -- Star_Paws subtune 1 melody -3.5pp, Wiz
            # subtune 2 drift unchanged -- so it is never the default.
            deficits.append(max(0.0, (want - values[k]) / multiplier))
        else:
            deficits.append(0.0)
    return deficits


def _drum_start_group(sid: SidFile, group_tempos, unit_tempos) -> Optional[int]:
    """The subtune whose rows size the drum sweep, or None to keep the shortest.

    The start subtune (`tracks.start_subtune_row_calls`) -- unless its tempo
    is not the player's own gate unit. `_drum_duration_steps` counts a note's
    rows as the duration counter's units, which holds where the row IS the
    gate's unit and fails where an opening step tempo (`$FE`) made it
    something else: Rasputin's gate is 2 frames (`[4, 4]` calls at `-S2`) and
    its subtune opens `$FE 02`, rows of 3 frames (`[6, 5]`), and the original's
    sweep reads `$0300` on every record where the formula gives `$0400` on
    the shortest row and `$0500` on the start subtune's. Declined there: the
    shortest row stays, and the file's bytes are unchanged.
    """
    g = max(0, sid.start_song - 1)
    if not group_tempos or g >= len(group_tempos):
        return None
    if unit_tempos is not None and (g >= len(unit_tempos)
                                    or unit_tempos[g] != group_tempos[g]):
        return None
    return g


def _aligned_play_groups(irc, tracks, subtunes_before: int):
    """`irc` with `play_groups` kept only where a group is a header subtune.

    A split subtune shifts the numbering (the rule `group_tempos` is read
    under above), and `wavetable._noise_tick_frames` looks a group up in the
    header's speed gates.
    """
    if len(tracks) // 3 != subtunes_before:
        irc.play_groups = {}
    return irc


def _slots_after_pulse(sid: SidFile, det: Detection, tracks, patterns,
                       pre_note_wave: bool, tempos) -> int:
    """Pattern slots the passes after `apply_pulse_phase` will ask for: the
    pre-note wave's copies (its own pass run with no ceiling, and counted),
    and, where the subtunes' rows differ in length, what
    `split_funk_gatetimers` needs for a longer-row split -- the reserve it
    keeps under the ceiling, and a copy of each pattern that subtunes of
    two row lengths play."""
    slots = 0
    if pre_note_wave:
        waves = start_waves(sid, det)
        if any(w is not None for w in waves):
            copied, _tracks, _written = apply_pre_note_waves(
                patterns, tracks, waves, sys.maxsize, every=every_subtune(det))
            slots += len(copied) - len(patterns)
    if tempos and len(set(tempos)) > 1:
        played: dict = {}
        for ti, track in enumerate(tracks):
            operand = False
            for b in track:
                if operand:
                    operand = False
                elif b == GT_ORDER_RESTART:
                    operand = True
                elif b < len(patterns) and ti // 3 < len(tempos):
                    played.setdefault(b, set()).add(tempos[ti // 3])
        slots += LONGER_ROW_PATTERN_RESERVE + sum(
            len(rows) > 1 for rows in played.values())
    return slots


def _apply_pulse_phase_late_last(patterns, tracks, writes, index, log,
                                 late: frozenset, late_reserve,
                                 reserve: int = 0, **kw) -> None:
    """`apply_pulse_phase`, the instruments in `late` (those whose table needs
    a lead-in row) taking only the pattern slots the others leave: their
    commands go in a second pass, on top of the copies the first made for
    every other instrument, and that pass also leaves `late_reserve()` slots
    to the passes after it (`_slots_after_pulse`). Laid with the others,
    Phantoms_of_the_Asteroid's record 2 filled the table to its limit -- the
    pre-note wave found no slot for its copies and subtune 1 lost pulse
    commands it had."""
    if not late:
        apply_pulse_phase(patterns, tracks, writes, index, log,
                          reserve=reserve, **kw)
        return
    for is_late in (False, True):
        part = [(ti, pos, {r: v for r, v in rows.items()
                           if (v[0] in late) is is_late})
                for ti, pos, rows in writes]
        apply_pulse_phase(patterns, tracks, [w for w in part if w[2]], index,
                          log, reserve=(max(reserve, late_reserve())
                                        if is_late else reserve), **kw)


# `Detection.master_fade` level meaning "D00 on the previous position's last
# event row" (the tune-end zero of the row-fetch spelling).
from .patterns import GT_ORDER_RESTART, MASTER_FADE_TUNE_END  # noqa: E402


def _master_fade_positions(tracks: List[List[int]], fade: tuple,
                           floor: int, written=None,
                           past_end: bool = False) -> List[dict]:
    """One {position: level} map per track, from `Detection.master_fade`.

    `written`, for the row-fetch spelling, is `group -> {position: tick}`
    (`master_fade.written_positions`): only a position some fetch sees is
    kept, because the formula's value for any other never reaches `$D418`.

    The play routine writes volume = base - position while that is 0..14, on
    the position array's element for voice `voice`; every subtune's list for
    that voice shares the variable, so each carries the fade where it is long
    enough to reach it. Positions are indexes into the flat Hubbard list
    (version 0: no command bytes before the `$FF` end).
    """
    base, voice = fade
    out: List[dict] = []
    for ti, track in enumerate(tracks):
        marks: dict = {}
        if ti % 3 == voice:
            seen = written(ti // 3) if written else None
            for at, b in enumerate(track):
                if b >= floor:
                    break
                if 0 <= base - at <= 14 and (seen is None or at in seen):
                    marks[at] = base - at
            # The level-0 write on the LAST pattern: the walk cannot see it
            # (the original fetches there from rows our decode calls silent),
            # but the formula's zero is the tune's end, written once.
            last = next((k for k, b in enumerate(track) if b >= floor), len(track)) - 1
            if (seen is not None and last >= 1 and base - last == 0
                    and (last - 1) in marks
                    and not (past_end and last in seen)):
                marks[last] = MASTER_FADE_TUNE_END
            # The fetch spelling clamps with `CMP #$0F / BCC / LDA #$0F`, so
            # past `base` the subtraction wraps and the next fetch writes $0F
            # again (Thing_on_a_Spring, position $48; the list then loops).
            # The per-frame spelling skips the store there and needs nothing.
            if seen is not None and marks:
                # `past_end` (`master_fade_fetch_row`): the restore may be
                # seen past the last position, on a fetch inside it
                # (Chain_Reaction, base = the last position).
                after = [at for at in seen
                         if base < at <= last + past_end]
                if after:
                    marks[min(after)] = 0x0F
        out.append(marks)
    return out


# Wavetable rows the plain conversion must leave free before `drum_alt_sweep`
# is taken (see `convert`). A measured threshold: W_A_R leaves 1, W_A_R_Preview
# 114. Only these two were measured.
DRUM_ALT_SWEEP_ROOM = 32


def convert(sid_path: str, log: Logger = print,
            max_rows: int = GT_DEFAULT_ROWS,
            terminate_patterns: bool = False,
            fmt: str = DEFAULT_FORMAT,
            dedup: bool = False,
            prune: bool = False,
            pack: bool = False,
            legal_restart: bool = False,
            silent_park: bool = False,
            force_park: bool = False,
            regrid: bool = False,
            slides: bool = False,
            effects: bool = False,
            status_bit6: bool = False,
            fold_transpose: bool = False,
            skip_gate: bool = False,
            initial_instrument: bool = False,
            sustain_exact: bool = False,
            no_hard_restart: bool = False,
            wide_hard_restart: bool = False,
            max_hard_restart: bool = False,
            row_hard_restart: bool = False,
            hard_restart_frames: int | None = None,
            no_test_restart: bool = False,
            two_stage: bool = False,
            voice_two_stage: bool = False,
            wave_alternate: bool = False,
            sfx_drum: bool = False,
            wave_program: bool = False,
            vibrato_command: bool = False,
            cut_release: bool = False,
            tie: bool = False,
            pitch_seq: bool = False,
            arpeggio: bool = False,
            arpeggio_default: bool = False,
            filters: bool = False,
            pulse: bool = False,
            vibrato: bool = False,
            rest_instrument: bool = False,
            rest_keyoff: bool = False,
            rest_wave_silence: bool = False,
            rest_program_stop: bool = False,
            rest_envelope_silence: bool = False,
            rest_park_twin: bool = False,
            compact_instruments: bool = False,
            engine: int = 0,
            tempo: int | str | None = None,
            real_firstwave_instruments: tuple = (),
            pulse_phase: bool = False,
            pulse_tie_hold: bool = False,
            drop_unnamed_instruments: bool = False,
            ilv_filter_routing: bool = False,
            gate_off_firstwave_instruments: tuple = (),
            tie_restart: bool = False,
            sfx_drum_bandpass: bool = False,
            sfx_bandpass_share: bool = False,
            sfx_drum_stage: bool = False,
            regrid_full_debt: bool = False,
            regrid_per_play: bool = False,
            regrid_prepay: int = 0,
            regrid_park: bool = False,
            regrid_unshare_rest: bool = False,
            regrid_park_shift: int = 0,
            regrid_phase: bool = False,
            regrid_phase_passes: bool = False,
            regrid_passes_first: bool = False,
            pass_fill: bool = False,
            regrid_floored: bool = False,
            first_rows: bool = False,
            aligned_firstwave: bool = False,
            named_firstwave: bool = False,
            pitch_tie_phase: bool = False,
            pitch_lead_tie: bool = False,
            drum_gate_off: bool = False,
            drum_fall: bool = False,
            vibrato_onset: bool = False,
            vibrato_early_delay: bool = False,
            vibrato_round_up: bool = False,
            vibrato_exact_speed: bool = False,
            tie_pulse_restart: bool = False,
            tie_late_pitch: bool = False,
            triangle_swing: bool = False,
            swing_record_depth: bool = False,
            lfo_wave: bool = False,
            call_pitch: bool = False,
            gate_swing: bool = False,
            gate_slide: bool = False,
            voice_arp: bool = False,
            unison_vibrato_phase: bool = False,
            vibrato_hold: bool = False,
            triangle_loop: bool = False,
            slide_tie_row: bool = False,
            pulse_resync: bool = False,
            vibrato_resync: bool = False,
            vibrato_rows: bool = False,
            vibrato_phase: bool = False,
            prev_class_firstwave: bool = False,
            rest_late_keyoff: bool = False,
            ilv_filter_resume: bool = False,
            master_volume: bool = False,
            pre_note_wave: bool = False,
            rest_wave_restart: bool = False,
            rest_bounds_reseed: bool = False,
            release_row: bool = False,
            pre_note_hr: bool = False,
            drum_pre_onset: bool = False,
            slide_command: bool = False,
            master_fade: bool = False,
            master_fade_fetch_row: bool = False,
            park_wave: bool = False,
            keep_hard_restart: bool = False,
            drum_sustain_gate_off: bool = False,
            release_held_stored_wave: bool = False,
            stored_wave_steps: bool = False,
            past_table_vibrato: bool = False,
            drum_long: bool = False,
            drum_long_outlast: bool = False,
            drum_fall_loop: bool = False,
            drum_held: bool = False,
            drum_split_tick: bool = False,
            wobble_copy_depth: bool = False,
            phase_split_over_passes: bool = False,
            drum_alt_fall: bool = False,
            ilv_start_cutoff: bool = False,
            drum_alt_sweep: bool = False,
            arp_gate_lattice: bool = False,
            pulse_phase_passes: bool = False,
            pulse_phase_spare_laps: bool = False,
            pulse_phase_lap_recut: bool = False,
            pulse_phase_thin: bool = False,
            pulse_carry: bool = False,
            pulse_carry_stair: bool = False,
            pulse_dwell: bool = False,
            pulse_dwell_long: bool = False,
            pulse_dwell_cover: bool = False,
            pulse_dwell_tail: bool = False,
            pulse_dwell_tail_band: bool = False,
            prev_class_after_dwell: bool = False,
            pulse_lo_phase: bool = False,
            pulse_lo_run: bool = False,
            tie_landing: bool = False,
            drum_two_row: bool = False,
            filter_strike_lag: bool = False,
            filter_priority: bool = False,
            row_schedule: bool = False,
            row_schedule_gap: bool = False,
            tie_vibrato_delay: bool = False,
            drum_note_fall: bool = False,
            gate_held_effects: bool = False,
            set_step_exact: bool = False,
            pitch_seq_laps: bool = False,
            testbit_firstwave: bool = False) -> bytes:
    """Convert a .sid to .sng bytes.

    max_rows is the pattern-slicing length. It defaults to 94 (what the
    original VB6 tool used, and what the byte-exact Commando fixture encodes);
    128 is Goattracker's real MAX_PATTROWS since v2.32 and produces fewer,
    longer patterns -- which shortens orderlists and converts some tunes that
    otherwise exceed Goattracker's limits.

    prune drops every pattern no track's orderlist references. It cannot
    change playback -- an unnamed pattern is unreachable -- but it does
    renumber the ones that remain, so it is opt-in like the other
    output-changing options.

    pack collapses runs of one repeated pattern into Goattracker REPEAT
    commands. It is the only option that shortens an orderlist, and so the
    only one that can rescue a tune from the 254-byte orderlist limit.

    legal_restart rewrites the out-of-range restart position that stands in
    for Hubbard's "tune ended" marker, which Goattracker's exporter
    (greloc.c:244) refuses outright -- so without it gt2reloc silently
    produces no .sid for those tunes. The tune loops instead of ending; see
    tracks.legalise_restarts.

    terminate_patterns appends an explicit ENDPATT row to every pattern
    slice that lacks one, matching what Goattracker's own saver writes.
    Off by default: it changes the bytes, and the Commando fixture encodes
    the original tool's unterminated output.

    slides reads a pitch-slide command's second operand byte in the players
    that have one, giving the true 16-bit step instead of half of it and --
    more importantly -- keeping the rest of the pattern in step. It applies
    only where detection found that fetch (det.slide_operand), so it is a
    no-op for 53 of the 95 corpus files and for the Commando fixture. Off by
    default because it changes the bytes of the 42 files it does reach.

    effects decodes the two bits of the instrument effect byte (+7) that the
    original mis-read: bit $02's chromatic rise, which it ignored entirely,
    and bit $04's arpeggio with a zero interval nibble, for which it invented
    an octave-up arpeggio the player never plays. Both live in the wavetable.
    Off by default: the Commando fixture has six instruments in the second
    case and one in the first. See goatwriter._wavetable_entries.

    pulse writes the player's per-frame pulse-width sweep into the pulse
    table instead of freezing each instrument's duty cycle at its starting
    value. 414 records across 43 corpus files sweep; the rest have a zero rate
    and are unaffected. Off by default because it changes the bytes of those
    43 files. See goatwriter._pulse_program and detect._find_pulse_sweep.

    status_bit6 honours the player's bit-6-first status test (`BIT status /
    BVS`, detect.STATUS_BIT6_SHAPE): a $C0-$FE status byte consumes only
    itself instead of also an operand and a note the player never reads.
    Applies only where detection finds that shape (61 of 95 corpus files,
    Commando among them), so it is gated the same way slides is. Off by
    default: it changes the bytes, and the byte-exact Commando fixture
    encodes the old three-byte reading.

    compact_instruments drops the empty "Clear Voice" slot the VB6 original
    reserved at instrument 1, putting the player's record 0 there instead.
    Goattracker reserves nothing: its format stores instruments from 1 and a
    pattern column of 0 already means "no change" (readme:613, 1386), so the
    placeholder is inherited convention, not a requirement. It costs an
    instrument slot, five wavetable entries, and -- the reason it was noticed
    -- offsets every instrument number by one against the player's own
    numbering, which makes the file hard to read against the original. Off by
    default because it renumbers every instrument in every file, the byte-exact
    Commando fixture included.

    rest_instrument carries an instrument change that lands on a rest with the
    rest itself, instead of the C-0-on-instrument-1 the original tool emitted.
    Goattracker latches the instrument column whenever it is non-zero, before
    and independently of the note test (gplay.c:912-914), so a $BD row can
    carry the change and sound nothing -- where instrument 1 is the hardcoded
    Clear Voice, all-zero ADSR with the testbit set, i.e. a click and a
    retrigger. 1422 rows across 64 corpus files. Off by default because it
    changes the bytes of those files, the byte-exact Commando fixture among
    them; found by ear, and no dimension of FIDELITY.md reports it.

    rest_envelope_silence writes `CMD_SETSR $00` on a bit-6 rest, which is
    what the player does there: all 21 corpus players that silence on such a
    rest zero the voice's envelope pair in the branch itself
    (detect._find_rest_silence_envelope), so the note that was sounding stops
    dead. A Goattracker KEYOFF clears only the gate, so without this the
    record's release nibble plays out across a gap the original silences --
    ACE_II's two lead instruments carry release 9 and ring through 575 of its
    voice-1 frames where the original's ADSR reads $0000. Not the same lever
    as cut_release: that zeroes the nibble in the *instrument*, which is right
    only for the 33 players that cut at every note end. These 21 cut at the
    rest alone and their ordinary note ends do sound the release.

    fold_transpose recovers the orderlist transposes Goattracker's +14
    ceiling used to clamp away, by keeping `T mod 12` in the orderlist and
    folding the whole octaves into a copy of each pattern the step plays.
    17 corpus files carry such a transpose and five of them are audibly
    detuned by it -- up to 34 semitones. Costs one pattern-table entry per
    distinct (pattern, octaves) pair; steps whose notes have no room to rise
    are left clamped. Off by default: it changes the bytes of the files it
    reaches. See tracks.fold_transposes.

    real_firstwave_instruments names the GT instrument numbers (1-based,
    matching a pattern row's instrument column AS WRITTEN, i.e. BEFORE
    `drop_unnamed_instruments` renumbers them -- songview shows the
    post-drop number; 5_Title_Tunes' preset (1, 2, 3, 5, 6, 8) is
    (1, 2, 3, 4, 5, 7) in the opened file, record 4 being dropped;
    tests/test_firstwave_numbering_after_drop.py) whose "first frame" byte is
    the record's own waveform with the gate forced on, rather than the
    neutral testbit-only byte every instrument gets by default -- the same
    byte `no_test_restart` changes, but per instrument instead of for the
    whole file. `no_test_restart` recovered ACE_II's drum (instrument 1 on
    voice 2, melody 37% -> 99.6%) but broke voice 1 at the same time (100% ->
    14%, a different mechanism, in the wavetable-entries code this option
    does not touch) -- so a file-wide flag cannot ship the fix without the
    regression. Naming only the instrument that needs it avoids that: empty
    by default and byte-inert everywhere it names nothing. See
    goatwriter._write_instruments.

    gate_off_firstwave_instruments names GT instrument numbers the same way
    whose firstwave is the record's own waveform with the gate CLEARED
    (`waveform & $FE`; goatwriter.instruments.gate_off_firstwave) instead of
    the testbit `$09`. The init call writes only `$D404`, and `$09`'s gate
    bit opens every note one frame before the original does
    (tests/test_firstwave_gate_edge.py). Only that byte changes: the
    wavetable keeps the testbit's lead-entry layout. Where both lists name an
    instrument, or `no_test_restart` is set, the real-waveform byte wins.
    Empty by default, so byte-inert where it names nothing; a per-song,
    hand-recorded choice, because forced on every instrument it trades
    columns per song (run record gate-off-firstwave-option). A named record
    whose own waveform has the gate CLEAR writes no waveform on the init call
    (`$FF`), so its gate closes on call 1 with the pitch
    (goatwriter.instruments.fetch_gate_firstwave).

    wave_alternate emits effect bit $02's DERIVED alternate waveform
    (det.wave_alternate_noise: `AND #$07 / ORA #$80`, noise at the voice's
    own control bits) in the two players that derive it rather than table it
    -- Chicken Song and Hollywood or Bust. Per song and off by default. It
    cost Hollywood or Bust 11.5 points of melody until v0.5.589, because the
    alternation dropped the record's bit-$04 arpeggio, which reads the same
    counter (`det.wave_alternate_arp`); it now carries it, and the melody
    cost is gone -- what is left is the gate-edge-anchored onset column
    (figures in presets.EXCLUDED_FROM_ALWAYS). Byte-inert on every other
    file. Chicken Song's record 3 also carries bit $01's frequency fall on
    the alternation's rows (`goatwriter.stored_fall`).

    aligned_firstwave puts the note-init call's gate write on the pitch's
    frame. Goattracker's init call writes only `$D404` (player.s
    mt_newnoteinit); the note's frequency arrives one call later. So the
    gate-ON firstwave `no_test_restart` writes opens every note's gate on a
    call the pitch has not reached, and the whole gate envelope -- rise AND
    fall, because the gatetimer counts from that call -- sits one frame ahead
    of the pitch (Chicken_Song and Hollywood_or_Bust: every rise and fall at
    -1 once `fidelity.startup_lag` stopped counting the stale-pitch frame).
    This option spends the init call on the record's own waveform with the
    gate CLEAR on every instrument (`gate_off_firstwave_instruments` over all
    of them, `goatwriter.instruments.gate_off_firstwave`), keeps the wavetable's
    lead entry, so gate and pitch land together on call 1, and gives each
    such record a gatetimer one call shorter, so the gate is off for the span
    it was off for before (the init call is now one of its calls). It
    OVERRIDES `no_test_restart`, whose real-waveform byte and `written`
    layout are the other spelling of the same call. Off by default and per
    song (presets.EXCLUDED_FROM_ALWAYS): it moves the columns both ways, so
    adoption is a measurement per file.

    testbit_firstwave is `aligned_firstwave` with the note-init call's frame
    silent: every record that would open on its own waveform with the gate
    clear opens on the test bit, its own sync and ring bits and the gate
    clear (`$08 | (waveform & $06)`, `goatwriter.instruments.
    silent_gate_off_firstwave`). The gate, the gatetimer trim and the
    wavetable are `aligned_firstwave`'s, which it implies; what differs is
    that the call does not sound the new note's waveform on the old note's
    pitch. Off by default and per song (presets.EXCLUDED_FROM_ALWAYS);
    byte-inert where it is off.

    named_firstwave lets the note-init call's frame carry the original's
    pitch step in a way siddump can read. siddump names a tie, a note or an
    attack only on a frame whose waveform is >= $10, and the testbit `$09`
    every instrument writes there selects none -- so at -S2 and above, where
    the previous call of the same frame has already stepped the arpeggio or
    vibrato, the step is in the register and unreadable, and the original's
    tie on that frame is charged to us (`tie_orig_only_firstwave`). With the
    option every instrument's firstwave is `goatwriter.instruments.
    named_testbit_firstwave`: the record's waveform with the test bit set
    and the gate CLEAR (`waveform & $FE | $08`). Everything else is as
    `gate_off_firstwave_instruments` over all instruments, which it implies
    (the gatetimer is NOT trimmed, as
    `aligned_firstwave` does). At -S1 the init call writes no pitch at all
    (player.s `mt_loadregswaveonly`), so nothing is carried and the option
    can only move the gate rise. `aligned_firstwave` overrides it; the real
    firstwave lists override it per instrument. Off by default and per song
    (presets.EXCLUDED_FROM_ALWAYS); byte-inert where it is off.

    pitch_tie_phase gives each legato tie on a bit-$10 record the phase block
    of the state it is fetched in (`goatwriter.pitch_seq_tie_plan`): the
    original's tie restarts no phase cell, and the legato clone it is
    respelled on restarts its record's wavetable, whose single block carries
    ONE phase. Needs the legato clones (the note_flag family) and a bit-$10
    clock read from the file (`pitch_seq`, GTS5); patterns are copied and
    repeats written out so each tie row is fetched in one state. With
    `phase_split_over_passes` too, the notes' phase clones and the ties'
    blocks are laid out in one build: every minority state gets its clone,
    the entry-instrument split runs beside them, and a looping orderlist is
    written out for as many laps as fit, since the cell runs on over the
    restart (`arpeggio.pitch_seq_lap_tracks`, Star_Paws). Off by default and
    per song (presets.EXCLUDED_FROM_ALWAYS); byte-inert where it is off.

    tie_pulse_restart respells a tie as a legato clone where the only thing
    its landing replays is the per-voice pulse sweep (the "voice" restart
    family, `goatwriter.build._restart_heard`): the player reseeds the
    sweep there. Off by default and per song: the clones cost pitch --
    measured at 03eb34f + the absolute per-voice triangle reading, 180 s,
    presets, International_Karate bend_ratio 1.098 -> 1.184 and
    travel_ratio 1.060 -> 1.095, Formula_1_Simulator bend 0.642 -> 0.627,
    for pulse_span .099 -> .074 over 1 on International_Karate and aud
    inside its 0.009 noise on every mover (historical). No corpus file
    reached the branch before that reading, so off is byte-inert
    everywhere else.

    pulse_tie_hold re-aligns a free-running pulse sweep after every tie on a
    per-record-bounds player whose fetch path never reaches the sweep
    (`detect.pulse_fetch_skips_sweep`, 29 corpus files): the original's width
    holds one frame at each row fetch, a tie included, and a tie row's
    command column is its `CMD_TONEPORTA`, so the phase the sim holds is
    written on the first free hold row behind an empty one instead
    (`patterns.collect_pulse_phases` `tie_hold`; every other note is left to
    `pulse_phase`). Runs the pulse-phase walk for the ties alone where
    `pulse_phase` is off. Off by default and per song
    (presets.EXCLUDED_FROM_ALWAYS); byte-inert where it is off or the player
    lacks the shape. Costs pattern copies and pulse-table entries, so a file
    whose pattern table is full keeps its sweep. A pulse table too full for
    every record's tie phases sheds the ties of the records that lose their
    entries (`collect_pulse_phases(tie_skip=)`) and lays the rest: Flash_Gordon
    forced, 7 -> 111 phase rows, aud .9466 -> .9505 (7e988ed, -t 180).

    tie_late_pitch keeps a plain wavetable program's third entry from
    writing the pitch at a 3-call row. That entry runs on the NEXT row's
    init call, and where the next row is a tie (`CMD_TONEPORTA 00`) it
    writes the tie's new note a call before the original's tie lands
    (Gremlins, 69 of 69 voice-0 ties one tick after their attack: ours +2
    frames, the original +3). Off by default and per song: it moves bytes in
    every file with a 3-call plain record (38 of 89 at v0.5.668), and the
    measured effect is in the task's finding (`--presets` entry's
    tie_late_pitch).

    triangle_swing plays a global-triangle vibrato record's own swing frame
    by frame (goatwriter/triangle_swing.py). The player adds
    `fold(counter & 7) * (interval >> (byte + 1))` with fold 0 1 2 3 3 2 1 0
    off one counter for the tune, so the note sits at the bottom of the swing
    and the phase is the tune's; Goattracker's vibrato swings around the note
    and restarts at it. The notes the player vibrates name a copy of their
    instrument whose wavetable is that swing as a loop, and a bit-$02 fall
    carries it on the frames between its stores. -S1 and -S2 only. Off by
    default and per song (a `--presets` entry's triangle_swing).

    swing_record_depth, with triangle_swing, leaves the record's vibrato on a
    note where it swings nearer the player's peak-to-peak than the loop does:
    the loop's unit is the interval in Goattracker's note table, the player's
    the interval in its own, and where ours reads one unit high on an odd unit
    the record, which halves it, spells the player's (Monty_on_the_Run note
    50, 111 against 108). Off by default and per song; without triangle_swing
    it changes nothing.

    voice_arp emits effect bit $04's per-VOICE arpeggio (Ninja $CB1E,
    detect._find_voice_arp: note + interval,X wherever the per-note counter
    AND mask,X is nonzero), frame by frame with the outer gate's skipped
    calls held (goatwriter.arpeggio.voice_arp_entries). Off by default and
    per song: a trade on the harness -- Ninja's voice 2 pitch at the
    gate-aligned lag goes from 1536 to 512 frames >0.5 st off in 90 s (the
    512 are the init call's frame, which writes no frequency), `aud`
    .851 -> .880 and `onset` 75% -> 100%, but `melody`/`seq` read 100% ->
    61% because they name ours by its first post-attack pitch, which is now
    the interval (task missing-pitch-effects-pygmies-ninja-nemesis, e0b17bd,
    -t 180, presets; historical). Bit $01's per-voice alternation on the
    same counter takes the same skip-aware block, under this option too
    (alone it reads `wave` .879 -> .855, `aud` .851 -> .843). Byte-inert on
    every file without the block.

    unison_vibrato_phase starts a doubled note late on the voice whose
    classic vibrato counter lags the other's in the original
    (`unison_vibrato`): two voices on one note and one vibrato record carry
    their free-running counters' offset as a chorus, which Goattracker's
    per-note restart puts back in phase. The lagging voice's note takes a
    clone of its record with `vibdelay` longer by the offset's share of the
    entry's period; its patterns are copied. Only the clamp-then-step-back
    update, all absolute,X (International_Karate's `$AFF7`), is read.

    prev_class_firstwave gives a note whose record opens on a gate-off real
    firstwave the PREVIOUS note's last waveform on its init frame, as the
    original's chip holds it, by cloning the record per predecessor class
    (`prev_class_firstwave`).

    triangle_loop plays the global-triangle dialect's vibrato as one
    looping wavetable program a depth (`goatwriter.tri_loop`): the player's
    folded counter holds the pitch at both ends of its swing, two frames in
    eight, where Goattracker's vibrato moves it on every frame. Rows of two
    frames at -S2 only; a song on another grid is left byte for byte.

    vibrato_hold replaces the classic vibrato's per-call
    speed-table entry with a frame-held wavetable program (`vibrato_hold`):
    the original moves a voice once a frame and holds each value, where the
    instrument vibrato steps on every play call (multiplier > 1) or skips
    tick 0 of every row (multiplier 1, rows of 2 or more calls). Records with a one-frame
    half-period, a looping or pointed-into wave program, or a song whose
    update is stretched (outer gate, dwell, extra depth shift) keep the
    per-call entry.

    slide_tie_row starts a tied slide event's slide on its own row where
    the tied note is the note the voice already sounds (`slide_tie_row`):
    the tie's `CMD_TONEPORTA 00` has nothing to land, so row 0 carries the
    slide and a multispeed row's worth of slide is no longer lost.

    pulse_resync re-aligns the bounds engine's pulse sweep after a tie or
    a rest on the finished song (`goatwriter.pulse_resync`): the original's
    sweep holds the frame it fetches a row on, takes a tied instrument's
    rate and bounds, and starts again on a rest (or only holds there). The
    pulse rows no play of the song reaches pay for the entries.

    vibrato_resync holds the duration-gated classic vibrato through ties and
    rests in the original's phase, period and depth on the finished song
    (`goatwriter.vibrato_resync`): one looping wavetable program a vibrato
    byte, entered by `CMD_SETWAVEPTR` on a free hold row after each fetch.

    vibrato_rows plays the same vibrato from the command column where the
    wavetable holds no program for it: a `CMD_VIBRATO` on every free row of a
    swing, the speed and the turning point those of the player's counter on
    that row (`goatwriter.vibrato_rows`). Reaches the players that wait for a
    note of a length and those that wait for a note's own age.

    vibrato_phase starts each vibrating note of the first
    lap, where the wavetable has room, in the original's free-running
    triangle phase (`vibrato_phase`): the note's record is cloned per class
    (zero-speed `$F4` steps, a frame-4 move) onto a held program, and the
    patterns are copied per orderlist position. At -S1 a class is a jump into
    an explicit up/down cycle instead (no free call for a zero-speed step) and
    the program is stopped, `CMD_SETWAVEPTR 0`, on the row before a tie or
    slide that follows it, so it cannot starve that slide; a note with a
    pitch command on any of its own rows is left out. Notes whose class has no room
    keep the record's per-call vibrato; a file whose clock, counter or age
    gate it does not read is left byte for byte. Runs before `vibrato_hold`,
    whose held records it would decline.

    pitch_lead_tie writes, on the command-free rest row before each note
    whose record's firstwave is a gated real waveform, that note with
    CMD_TONEPORTA $00, so the voice already holds the note's pitch when the
    init call -- which writes `$D404` alone (player.s mt_newnoteinit, line
    909) -- opens the gate. Without it that call sounds the PREVIOUS note's
    frequency at full level for one frame (Monty voice 2's 0:38 drum: D-3
    where the original plays E-2). A pattern's row-0 note is led from the
    last row of the pattern before it; where that pattern is followed by
    row-0 notes wanting different ties it is copied per tie (and a repeat
    into itself split), within MAX_PATTERNS. Costs whatever the previous
    note does with the pitch on the tie row: silent once it has released,
    heard where it is still gated. Off by default and per song
    (presets.EXCLUDED_FROM_ALWAYS); byte-inert on a file with no gated
    firstwave record. See pitch_lead.

    drum_gate_off keeps the drum block's gate-off where the conversion held
    the gate on a drum-flagged record (bit $01, routine detected, notes
    longer than one row). Three places: a drum+arpeggio record's noise tick
    is written gate-off at -S1 (`_drum_tick_noise`'s rule; Commando `$5331
    LDA #$80 / STA $D404,Y`); such a record whose envelope sustains keeps
    the drum's gate-off tail instead of the sustaining-record rule's held
    gate (Commando's arpeggio, ADSR $064B: the player's `$5324 AND #$FE`
    closes the gate whatever the sustain); and effect bit $02's alternation
    on a drum record takes the drum's gate mask after the tick (Deep Strike
    `$C302 LDA #$FE / STA $C4AF,X`). The note then rings on its release,
    as the original's does, instead of riding its decay. Off by default
    and per song; byte-inert on a file with no such record. See
    goatwriter.wavetable._wavetable_entries.

    drum_fall emits bit $01's 16-bit drum fall where the player has it
    (`detect.DRUM_FALL16_SHAPE`, Tarzan only): on the row after each drum
    note a CMD_SETWAVEPTR into a head that clears the gate and a chain of
    `F2` steps of the player's `$0080` a frame, bounded where the player's
    own high-byte guard stops it (`goatwriter.drum_fall`). Needs `effects`
    and gts5. Off by default and per song: it is a trade -- the fall and the
    gate-off are the player's frame for frame, but the NEXT note's init call
    (which writes `$D404` alone) now sounds the fallen frequency where it
    sounded the unfallen one, and every attack-named column reads that
    frame (Tarzan at -t 180 under presets: melody 99% -> 42%, travel 0.31x
    -> 0.83x).

    lfo_wave emits the command-table engine's LFO-table vibrato
    (detect.TableVibrato: Hollywood or Bust, Chicken Song) as a per-frame
    wave program instead of Goattracker's vibrato: entry 0 the note, then
    one portamento step a frame by the table's own change in position, at
    a note-relative speed of the player's unit, looping over the table's
    period from the index the walk replays for the record's notes
    (goatwriter.lfo_wave). Only records with no effect bit of their own and
    a power-of-two count, at -S1 and GTS5. Off by default and per song: it
    trades (a slide under such a record moves only on its held frames;
    figures in presets.EXCLUDED_FROM_ALWAYS). Byte-inert on every file
    without the LFO table.

    gate_swing plays the global triangle of a player behind an entered outer
    gate on the player's own ticks and phase, as wavetable programs, and
    gate_slide its slides (goatwriter.gate_ticks). Off by default and per song.

    call_pitch writes the same engine's two per-call pitch blocks, the LFO
    table and the stored-waveform fall, as wavetable programs on the finished
    song: every note enters the swing at the index the player's walk has
    reached there, in later passes of the loop too, and falls on its voice's
    own waveform (goatwriter.call_pitch). At -S1 and GTS5. Off by default and
    per song. Byte-inert on every file without the LFO table.

    vibrato_onset starts the instrument vibrato on frame 1 of the note
    where the original's does -- a classic player whose vibrato gate is a
    DURATION threshold (detect.VibratoGate form "duration": a note that
    qualifies vibrates from the frame after its fetch) and the LFO-table
    player, which gates nothing. The plain program's re-pitching `/00`
    steps are respelled `/80` and `vibdelay` is put on the frame-1 call,
    as `_free_gate_calls` / `_classic_gate_refine` already do for a counter
    gate; a record whose program writes the frequency on a later step
    (a waveform-changing program) keeps its bytes. Off by default and per
    song (presets.EXCLUDED_FROM_ALWAYS): it trades -- an over-deep swing
    sounding from frame 1 reads as a different note (Hollywood_or_Bust
    subtune 2 melody 0.657 -> 0.630, v0.5.583), Formula_1's reversals
    1.002 -> 0.860, and Mozart's original moves on frame 2 or later on
    every note measured, not 1 (docs/OPTIONS.md).

    vibrato_round_up rounds a classic bound/shift vibrato's tick-0-
    compensated half-period UP instead of to nearest. The swing is `(cmp +
    2) * speed` and `speed` is a whole shift, so the fraction `round` drops
    cannot be paid back there; this buys it from the rate. Off by default
    and per song (presets.EXCLUDED_FROM_ALWAYS): Delta subtune 11 depth
    .761 -> .932, travel .739 -> .805, bend .649 -> .706, reversals 1.009
    -> .927 (v0.5.674, -t 180, historical; docs/OPTIONS.md). Byte-inert
    unset, and on every file with no classic entry.

    vibrato_exact_speed writes a classic bound/shift vibrato's step as an
    absolute speed on every hold row of the note, one entry per pitch
    (goatwriter.vibrato_speed). The instrument's own entry is note-relative
    and can only halve, so a call rate that is no power of two (-S10 behind
    an outer gate: 11) misses the depth or the period. Off by default and
    per song (presets.EXCLUDED_FROM_ALWAYS). Needs vibrato_command and gts5.

    vibrato_early_delay takes the one effect call tick 0 does not run off
    a classic bound/shift vibrato's `vibdelay` floor (`multiplier + 1` ->
    `multiplier`, where rows are 2 calls or longer), so the oscillator
    starts on the first call of frame 1 and not one effect call after it.
    Off by default and per song (presets.EXCLUDED_FROM_ALWAYS): it moves
    every classic-vibrato file whose delay is the floor, and it trades --
    Sigma_Seven tiefr .584 -> .595, bend .607 -> .648, travel .643 -> .677,
    cents .969 -> .972 against aud .9552 -> .9545 (task
    listen-sub99-sigma-seven, v0.5.676, -t 180, historical;
    docs/OPTIONS.md).

    drop_unnamed_instruments removes, from the finished file, every
    instrument record no pattern row names, and renumbers the instrument
    columns to match; instrument 1 is always kept, because both players
    start every voice on it (gplay.c:62, player.s:621). Knucklebusters'
    record 27 -- $00 $00, pulse width $000, an empty wavetable block, named
    0 times -- is the case that asked for it. The packed .sid is unchanged
    (greloc.c:291 already drops them); the tables are left as written.
    Applied after every pass, so `real_firstwave_instruments` and the clone
    passes still number instruments as written. Off by default: the Commando
    fixture carries one such record (its instrument 13). See
    instrument_drop.

    ilv_filter_resume keeps a running filter sweep running through the notes
    the interleaved player's `$84` precedes: those notes do not restart their
    record's filter program (`$1324 BNE $1389`), and Goattracker restarts it
    on every note that names an instrument with a filter pointer. Each such
    note names a clone of its instrument with no filter pointer instead
    (`goatwriter.ilv_filter_resume`). Needs `filters`; reaches only files
    with `det.ilv_filter` and a `$84` before a filtered record's note. Off by
    default: it moves the bytes of the files it reaches. Where the file's
    filter sweep is the first-leg-only one (a `$87` names start cutoffs) and
    its filtered notes share one length, the sweep also holds on each note
    start as the player's does and each `$87` note names a clone starting at
    its own cutoff (`goatwriter.filters.ilv_hold_period`, `ilv_filter_resume`;
    Radio_ACE).

    ilv_filter_routing writes the interleaved player's per-voice filter
    routing as CMD_SETFILTERCTRL (B) commands at every row where the union of
    the voices' routed bits changes, instead of routing all three voices from
    every program's params row (`goatwriter.ILV_FILTER_ROUTING`) and the gated
    instrument clear. Needs `filters`; reaches only files with
    `det.ilv_filter` and a program with a passband. Off by default: it moves
    the bytes of the files it reaches. See goatwriter.ilv_filter_routing_plan.

    tie_restart spells a tie in the classic players WITHOUT the legato
    marker (`goatwriter.classic_tie_restart_family`: Commando, Monty on the
    Run, International Karate and 32 more) as a plain note on a legato clone
    of its instrument, the spelling `legato_tie_clones` already gives the
    marker players' unflagged ties: those players re-run the whole
    instrument start -- waveform with the gate, pulse, AD, SR, the effect
    counters -- on every fetched note, tied or not, where `CMD_TONEPORTA 00`
    skips all of it. Only a restart that is HEARD is respelled (another
    record, a block or sweep the restart replays; `build._restart_heard`):
    one that writes what the voice already holds keeps the old spelling,
    and so does one whose restarted block would leave the arpeggio
    counter's phase. Needs `tie`. Off by default: Commando is one of
    these players, and the fixture encodes the old spelling (its own ties
    all restart silently, so presets move none of its bytes either).

    master_volume writes one CMD_SETMASTERVOL (`D0v`) per subtune carrying
    the $D418 volume nibble the original holds (`Detection.master_volume`,
    read from `detect.FILTER_MODE_ENTRY_SHAPE`), where that is below $F;
    GoatTracker plays $F otherwise. Placed in `build_sng` after every tempo
    is written, on a free row 0 that is no subtune's voice-0 entry
    (`patterns.apply_master_volume`). Off by default: it moves the bytes of
    the files whose original holds a lower level, and nothing adopts it yet.

    pre_note_wave writes `CMD_SETWAVE` with the control byte (gate clear) of
    the instrument each voice of subtune 0 starts on, on the first free row
    before its first note: the original's player writes the held instrument's
    control byte every frame, rests included, so a voice that opens on rests
    already shows that waveform while Goattracker shows `$00`
    (`pre_note_wave.py`; the wave column charges those frames). Reads
    `Detection.init_instrument` / `initial_instruments`; a player that keeps
    the index in zero page and never initialises it (Samantha_Fox_Strip_Poker)
    falls back to `Detection.zp_start_instrument` and is walked in every
    subtune, not only subtune 0. Off by default: it moves the bytes of every
    file it reaches.

    rest_wave_restart restarts the tabled waveform alternation's toggle on a
    REST: `CMD_SETWAVEPTR` on the KEYOFF row of a record whose effect bit $02
    selects the alternation (`goatwriter/rest_wave_restart.py`). The original
    zeroes the per-voice call counter whose low bit picks the waveform in the
    fetch a rest shares with a note; a plain KEYOFF leaves the previous
    note's program in whatever phase it was. Reads `Detection.wave_alternate`
    (21 corpus files carry it). Per song, off by default: where the original
    does not re-phase on a rest, or our rest rows land a frame off, it moves
    the toggle the wrong way (Knucklebusters tie_ratio .898 -> .866,
    Zoolook tie_agreement 85 -> 82).

    release_row gives a gate lead longer than one row: a KEYOFF on the rest
    row before each note plus a short gatetimer, a lead of one row and that
    gatetimer (`goatwriter/release_row.py`). The lead is `hard_restart_frames`
    (frames x multiplier calls) and must lie between one row and two, which
    no gatetimer reaches alone (`gplay.c:334`). W_A_R: the original clears the
    gate 3 frames before every note, ours 2 (gate 77%). Per song, off by
    default: set it with `hard_restart_frames` the original's lead.

    drum_pre_onset writes each per-frame (effect bit $01) record of a player
    that ends a note with an $0000 envelope cut at release 0 and points it at
    a copy of its wavetable program with `$F6 sr` after the first gate-on row,
    so the record's own release no longer arrives on the note-init call, a
    call BEFORE the attack, where the original still holds $0000
    (`goatwriter/drum_pre_onset.py`). Needs `cut_release` and `effects`.
    Per song, off by default.

    slide_command writes a wave program's slide frame at `-S1` as the
    player's own 16-bit step: the slide's wavetable entry leaves the
    frequency alone and the pattern row the frame falls in carries a
    `CMD_PORTADOWN` whose speed is the opcode's operand, which both
    Goattracker players run on a call whose wavetable row writes no note
    (`goatwriter/slide_command.py`). Per note, on the free row most of its
    plays put the frame in from tick 1, where that is the smaller pitch
    error over all of them; the other notes keep the whole-semitone entry.
    Needs `wave_program`. Per song, off by default.

    pre_note_hr writes the player's pre-note hard restart: the six
    interleaved-classic players write a constant attack/decay and
    sustain/release pair exactly 2 frames before every gate-on of a note of
    seven frames or more (`goatwriter/pre_note_hr.py`). Goattracker has one
    event before a note, welded to the gate-off, so this puts a
    `CMD_SETWAVEPTR` on the rest row before the note, pointing at a wavetable
    program that waits and writes the pair at that distance. The pair is read
    from the player's bytes; a file with none is left alone. Per song, off by
    default.

    master_fade reproduces a volume the play routine derives from a voice's
    orderlist POSITION (`LDA #base / SEC / SBC pos / ... STA $D418`,
    `Detection.master_fade`; Sanxion's fade to silence over its last 15
    positions): each of those positions' pattern is copied with its own
    `D0v` on row 0 (`patterns._apply_orderlist_master_fades`, called from
    `reindex_tracks` before `pack_repeats`, which would fold the unrolled
    repeats back). Only for the version-0 orderlist, where the position is
    the flat index. Off by default: it moves the bytes of the files it reaches.

    master_fade_fetch_row puts each of the row-fetch spelling's `D0v` on the
    row where the original writes it, the first fetch on any voice that sees
    the new position (`master_fade.fetch_places`), in place of row 0 of the
    position's pattern, and reaches the restore past the last position of a
    looping list. It also lets a version-9 orderlist be read
    (Chain_Reaction). Needs `master_fade`. Off by default.

    park_wave writes waveform `$00` on the silent park (`master_fade.
    park_end_wave`, `tracks.WAVE_PARK_PATTERN`) of a song whose player zeroes
    `$D404` on every voice when it stops (`Detection.stop_zeroes_ctrl`). The
    plain park only closes the gate, so each voice rings out its release
    against the original's silence. Needs `legal_restart` and `silent_park`.
    Off by default: it moves the bytes of every parked file with that player.

    drum_long carries the bit-$01 drum's high-byte fall on the drum notes
    LONGER than their record's median length. `_drum_entries` writes one
    sweep depth per record from `median_played_durations`; Monty_on_the_Run's
    record 1 is played at four rows (G-5) and two (G-6, G-7), its median is
    two, and the four-row note's `3426 -> 3126` fall never reached the chip.
    The option puts a `CMD_SETWAVEPTR` on the row after each such note into a
    gate-off head and a shared `CMD_PORTADOWN` chain (`goatwriter/drum_long.py`,
    -S2 and above only). Off by default: it moves the bytes of every file with
    such a record (Monty_on_the_Run, Devils_Galop, International_Karate).
    Where the table is too full for the chain (Thrust, 255 of 255 rows), the
    records whose blocks are identical store one copy
    (`goatwriter/shared_blocks.py`) and the plan is asked again; a plan that
    fits is not touched.

    drum_long_outlast is `drum_long`'s fall on every drum note that lasts
    past the record's own sweep, whatever the record's median. The player's
    block falls the high byte once a frame until the note's last unit, and
    `_drum_entries` writes one depth per record, the median note's:
    Thing_on_a_Spring's records 6 and 9 are played at three rows (one step)
    and six (seven), and the six-row notes stopped after one. Off by default:
    it moves the bytes of every file with such a note.

    drum_fall_loop carries the bit-$01 drum's high-byte fall on a note whose
    fall is longer than the record's own program can hold
    (`_drum_max_steps`' `DRUM_MAX_SWEEP_STEPS` frames), where the record is
    played long enough to carry a sweep at all (`drum_long` declines those). A
    chain of the whole fall is a wavetable entry per play call (216 on
    Formula_1_Simulator's E-6, against 56 free), so the fall is a two-entry
    loop and its LENGTH is a second `CMD_SETWAVEPTR` on the row where it
    ends (`goatwriter/drum_long.py`, -S2 and above only). Off by default: it
    moves the bytes of every file with such a note.
    drum_split_tick is INERT: the second and later noise frames of a ticked
    nibble-arpeggio record are always written gate-off above -S1, the first
    frame kept gated (`ticked_nibble_arp_entries`). It stays in the signature
    so a presets.json entry naming it (Bump_Set_Spike) still loads.

    drum_held gives the bit-$01 drum notes whose first unit ends on the outer
    gate's withheld call the noise frame the original holds there: a
    `CMD_SETWAVEPTR` on the note's row into a copy of the record's program
    with the noise twice, the pattern copied per distinct spelling
    (`goatwriter/drum_held.py`; speed gate of two or three calls and a
    readable clock only). Off by default: it moves the bytes of every file it
    reaches.

    drum_alt_fall puts the bit-$01 drum's high-byte fall inside the bit-$02
    alternation program of a record that sets both (Lightforce records 2 and
    16, effect `$23`: `-$0100` a frame for `(rows - 2) * frame-per-row` frames
    from the first ungated frame, the alternation going on beside it). The
    plain drum shape carries the sweep (`_drum_entries`) and `drum_long` the
    long notes' (`goatwriter/drum_long.py`), but both decline a record that
    alternates, so its fall never reached the chip. Players whose drum block
    is `detect.DRUM_SHADOW_DEC_SHAPE` only, `-S2` and above, and only where
    the record's wavetable budget leaves `attack.ALT_FALL_HEADROOM` entries
    beside the program (W_A_R's table is full and loses its record 10's
    arpeggio otherwise). Off by default: it moves the bytes of every file
    with such a record (Lightforce, Deep_Strike).

    wobble_copy_depth sizes a `$68` waveform-state copy's vibrato depth on
    ITS OWN pitch instead of the pattern-wide majority (`patterns.
    _note_wave_depth`, `stored_wave.COPY_DEPTH_EXTRA`), and clones the
    note-free pattern after it per carried index (`note_passes._wobble_clone`).
    Off by default: it moves Monty_on_the_Run alone, and its extra depth is a
    measured constant, not a derived one (see `stored_wave.COPY_DEPTH_EXTRA`).

    ilv_start_cutoff gives the interleaved record whose EVERY note starts on a
    `$87 nn mm` (Sun_Never_Shines' voice-0 filter record: 621 notes in 180 s,
    71 start values) its start cutoff per note: `CMD_SETFILTERCUTOFF nn` on the
    note's own row where the command column is free, and no cutoff row in the
    record's filter table, which would overwrite it a tick later. The file's
    other filtered records, which reload their own start at every note, keep
    the full ping-pong sweep rather than the one-row first leg a `$87` file
    otherwise gets. Per song and off by default.

    filter_priority gives a higher voice's filtered note row a filter-less
    clone of its instrument where a lower voice's live record is filtered too
    (`goatwriter.filter_priority`): the classic filter block runs once a
    voice in a descending loop, so voice 0's `$D416` write is the one that
    stays. Per song and off by default; adopted on Lightforce.

    row_schedule writes each row at the length the player's own counters give
    it (`goatwriter.row_schedule`): a row of 8/3 frames is 3, 3 and 2 frames,
    not three of one length, so the CMD_SETTEMPO changes from row to row, and
    a KEYOFF closes the gate on a note's last row, where the player's does.
    Read from the outer gate, the speed gate, the new-row test and the values
    the init leaves; a subtune whose rows are one length, whose counters are
    not read or which changes tempo itself keeps its bytes. Needs skip_gate
    and gts5. Per song, off by default.

    row_schedule_gap keeps the gate off for exactly a note's last row on the
    songs `row_schedule` writes, which is what the player does: its gap is 3
    frames after a row of 3 and 2 after a row of 2. The gate is closed by the
    gatetimer of the record the last row names instead of by a KEYOFF (two
    calls more), and every instrument opens on the gate-off firstwave, so the
    gate, the wave and the pitch start on one call; the vibrato chains
    (`vibrato_phase`) start on each note's own second row. A row with no free
    command cell is made up on the next, and a cell whose empty command ends a
    tie or a slide is not free: the tempo goes to another voice. A tied note
    names a clone whose vibrato delay is what the player's gate has left
    behind the tie's own row. Declined where the second pass would
    start elsewhere in the gate's cycle. Needs row_schedule. Per song, off by
    default. Not beside release_row, whose KEYOFF a row early then closes the
    gate twice and cuts a note of one row (Lion_Heart: melody .991 -> .654).

    tie_vibrato_delay names, on each tied note of a vibrating record, a clone
    whose vibrato delay is what the player's own gate has left there
    (`goatwriter.tie_vibrato`): nothing under a length gate, the whole gate
    where every fetch zeroes its counter, the gate less the note's age where a
    tie skips the zeroing. `row_schedule_gap` does it on the songs it writes,
    which this leaves alone. Per song, off by default.

    filter_strike_lag writes a classic filter record's resonance/routing byte
    ($D417) a frame after the strike instead of on it
    (`goatwriter.filters._strike_lag_head`): the player's store sits in the
    effects section a fetch frame jumps over, so the original's filter opens
    and closes one frame after the note (Saboteur_II: every one of 400 edges).
    Per song and off by default.

    pulse_lo_phase plans the plain accumulate engine's phase
    (`goatwriter.lo_phase`): a record's low byte is never reseeded -- a note
    fetch only copies it to the SID -- so each note opens on the width the
    last one left plus the ticks since, which `pulse_phase` plans only for the
    triangle engine. Only for the records whose vibrato byte is zero
    (`detect.Detection.pulse_lo_skip_field`: the carry the player adds with
    is exactly clear there), on a player with no outer gate. Needs
    `pulse_phase`. Per song and off by default (Master_of_Magic).
    The FOLDED accumulate (`lo = (lo + rate) | $40`, `detect.pulse_lo_fold`;
    Chimera, Crazy_Comets) is planned the same way by `goatwriter.
    lo_fold_phase`: exactly at one call a tick, and in chunks where a tick is
    a whole number of calls -- moving at `rate // calls` a call where that is
    whole (Last_V8), held as a staircase where the rate is under the calls
    (Game_Killer).

    pulse_phase_passes plans every later pass of the triangle engine's loop
    instead of anchoring the first (`patterns.collect_pulse_phases`
    `unroll_passes`): the orderlist is written out as many laps as the
    record's phases take to come round, each lap's notes carrying the
    phase the original reaches there. Needs `pulse_phase`. Per song and off
    by default (5_Title_Tunes).

    pulse_carry_stair lays each of those loops as the player's own staircase
    (a set row a step, a wait of `delay - 1` calls) over every lap of the
    sweeps' period, so a later lap costs no pattern and the width runs on
    over the orderlist's restart (`goatwriter.pulse_carry_stair`). Needs
    `pulse_phase` and one play call a tick; where it cannot be laid the other
    pulse options stand. Per song and off by default. Proposed for
    5_Title_Tunes.

    pulse_phase_spare_laps writes the second pass of the triangle engine's
    loop out on the finished song (`goatwriter.pulse_lap`), in the pattern
    slots nothing else took: a play gets a copy carrying the second pass's
    pulse pointers while a slot is free (the start subtune first, then the
    copies serving the most rows of the first 180 s at the tune's own call
    rate, then the most rows), and keeps the first pass's pattern otherwise. No pointer is laid
    that the first pass did not lay, so the pulse table and every first-pass
    pattern are the ones without it. Needs `pulse_phase` and the shared-table
    plan (not `pulse_carry`, `pulse_dwell` or a voice `pulse_phase_passes`
    wrote out). Per song and off by default (Human_Race).

    pulse_phase_lap_recut writes the passes of that loop in full, as many of
    the ones that start inside ten minutes as fit, and joins neighbouring
    patterns until the table holds them (`goatwriter.pulse_recut`): the rows
    played are the same, the patterns longer, and the orderlist's end goes to
    the pass whose widths the next one's are nearest. It also gives a
    first-pass note back the pointer its dropped copy carried. A voice that
    still does not fit is left to `pulse_phase_spare_laps`. Needs what that
    option needs. Per song and off by default (Human_Race).

    pulse_carry lays the triangle engine's sweeps as loops that run on
    across the notes of a record (`goatwriter.pulse_carry`): the record's
    pulse pointer is 0 and only a note the running loop does not serve carries
    a `CMD_SETPULSEPTR`, so a table that cannot hold an entry a phase holds
    every record. Needs `pulse_phase`; `pulse_phase_thin` is not consulted
    where it applies. Per song and off by default (Mozart, Gremlins).

    pulse_dwell lays them as loops that never turn, one a direction, whose
    steps and waits are the original's tick by tick (`goatwriter.
    pulse_dwell`): the frames the player's gate skips and the ticks it
    fetches on stand still, and a turn is a `CMD_SETPULSEPTR` on its row. It
    costs patterns instead of table rows: the first three minutes are said
    step by step and the rest of ten by the stored laps' nearest widths. A
    song that does not fit is left to
    `pulse_carry` or the plain plan. A player of several ticks a row, or whose
    record steps every few ticks, is laid on the finished song instead
    (`goatwriter.pulse_dwell_ticks`): the delay count is part of the phase, a
    turn inside a row is a lead into the other loop, and a command may take a
    row that only repeats the effect in force. Needs `pulse_phase`. Per song
    and off by default (Mozart; Monty_on_the_Run, Thing_on_a_Spring,
    Devils_Galop, Confuzion, Battle_of_Britain, Last_V8,
    Geoff_Capes_Strongman_Challenge).

    pulse_dwell_long plans `pulse_dwell_ticks`' loops past one lap, as far
    towards ten minutes (`pulse_dwell.PULSE_DWELL_SECONDS`) as GoatTracker's
    patterns and orderlists go: the width runs free across the orderlist's
    end, so a file planned for one lap replays the first pass's phases on
    every later one (Thing_on_a_Spring voice 2, from the second pass). A list
    too long for its plays has them joined (Master_of_Magic: 288 entries of
    254). With `pulse_phase_lap_recut` the passes it writes also name the
    pointers of a swept record that does not dwell. Needs `pulse_dwell`;
    only the finished-song spelling is reached. Per song, off by default.

    pulse_dwell_cover makes such a plan from the fewest pulse rows that say
    every width (`goatwriter.pulse_dwell_cover`), for a song whose own do not
    fit the table and are given up: a command on as many rows as that takes, a
    copy of the instrument for a note whose command column is taken, and a
    slide of tied notes read as rows that can carry one. No width is
    approximated; where the rows still do not fit, or the patterns, the plan
    is the one without it. Needs `pulse_dwell`. Per song, off by default
    (Devils_Galop, Battle_of_Britain).

    pulse_dwell_tail plays the passes past the end of such a plan, up to ten
    minutes, by the patterns the plan already has: each stretch by the stored
    pattern of the same rows whose width stands nearest the original's
    (`goatwriter.pulse_dwell_tail`). Without it the orderlist starts over
    there, on the first pass's phases. It costs orderlist entries alone.
    Needs `pulse_dwell`; only the finished-song spelling is reached. Per
    song, off by default (proposed for Battle_of_Britain and
    Thing_on_a_Spring).

    pulse_dwell_tail_band holds that tail to the widths the original has in
    the ten minutes it plays. Without it a width counts as the original's if
    the walk the tail is planned from reaches it, and that walk runs two laps
    further: on Last_V8 voice 1's band is $040-$FE0 against $8A0-$EC0, and
    the tail turned one step past $EC0. Needs `pulse_dwell_tail`. Per song,
    off by default (proposed for Last_V8).

    prev_class_after_dwell decides `prev_class_firstwave` on the song
    `pulse_dwell` has laid, not on the one before it. That pass is one choice a
    pattern row, the majority of the row's visits, and `pulse_dwell` writes
    patterns of its own for each play: decided before it, a row played after a
    noise tail and after a pulse tail holds one of the two on both (Last_V8
    C128 voice 1: 13 noise frames in 600 s where the original holds `$40` or
    `$10`). Needs `pulse_dwell` and `prev_class_firstwave`. Per song, off by
    default.

    pulse_lo_run lays the accumulate pulse engine's sweeps as loops that run
    on across the notes (`goatwriter.lo_run`): its low byte lives in the
    instrument record and nothing reseeds it, folded by an `ORA` or not, so
    the records get pulse pointer 0 and a command stands only on a note behind
    another program's, or where the loop has drifted. Planned on the finished
    song for up to ten minutes of its orderlists. Where the player can be read
    it takes `pulse_lo_phase`'s place. Per song, off by default (Chimera).

    tie_landing writes a tie that lands on another record's envelope as a
    note on a legato clone (`goatwriter.tie_landing`), per orderlist play and
    on the finished song: the ones `tie_restart` left because the same
    pattern row is entered on its own record elsewhere, or because a
    row-locked arpeggio needs no restart. Per song, off by default (Chimera).

    drum_two_row keeps a bit-$01 drum note of two rows on its noise, gate
    shut, up to the next fetch where status bit 5 leaves its end uncut
    (`goatwriter.drum_two_row`): the drum block has left by then and writes
    the record's own wave no more. Per song, off by default
    (International_Karate).

    drum_note_fall gives each note of a drum record that alternates its
    waveform (bits $01 and $02) the fall the player gives it: `$0100` a frame
    from the note's second row to its last, one or two `CMD_SETWAVEPTR`s a note
    (`goatwriter.drum_note_fall`). The programs hold one length for every
    note and step at the rate of a player whose gate stops the whole play
    routine. -S3 and above. Per song, off by default (Deep_Strike, W_A_R).
    Behind a gate the play routine enters, a drum record of bit $01 alone
    falls `$0100` a tick from its second row to the row before its last, and
    the notes `drum_held` holds turn their pitch on the player's own frames
    (`goatwriter.drum_tick_fall`; Bump_Set_Spike). With no outer gate, one
    whose own program falls too short falls `$0100` a frame on a two-row loop
    (`goatwriter.drum_frame_fall`; Crazy_Comets, any -S).

    gate_held_effects holds a bit-$01 drum's fall and bit $04's octave still
    on the frames where a play routine that returns at its outer gate runs
    nothing, and ends the fall where the note's own rows do: `CMD_SETWAVEPTR`
    on the rows where the record's one program and the player's part company,
    a copy of the pattern for each phase of the gate it is played in
    (`goatwriter.gate_held_effects`). -S2 and above. Per song, off by default
    (Rasputin).

    set_step_exact puts two of a wave program's absolute pitches in a row on
    the player's own frequencies where they stand under half a semitone apart
    and the grid names two notes: a portamento from the note onto the first,
    then the step between them (`goatwriter.wave_program._set_pitch_rows`).
    A slide of a record played at one note stands on its pitch from its first
    call (`_slide_pitch_rows`), and a note that starts on its frame's last
    call opens a call short, so every frame ends inside its own step
    (`goatwriter.late_start`).
    At -S1, where a frame has one call, only the step is the player's: the
    first pitch stays the grid's (Pygmies_Revenge). Per song, off by default
    (Thundercats).

    pitch_seq_laps writes a looping orderlist out for as many laps as bit
    $10's phase cell takes to come round, on a file whose notes get a phase
    clone each and whose ties need none (`arpeggio.pitch_seq_lap_tracks`;
    `pitch_tie_phase` with `phase_split_over_passes` does the same where they
    do). The cell steps on over the restart, so a loop whose length its
    period does not divide starts every lap in another state, and one lap's
    pattern copies replay the first's for ever. Beside `regrid_phase_passes`
    voice 0's loop is written out before the long rows are placed, where that
    pass would copy the finished first lap (Nineteen: 11333 frames a lap, 2 of
    3; `det.voice_laps`). Per song, off by default (Pygmies_Revenge: 14848
    frames a lap, 1 of 3).

    phase_split_over_passes lets bit $10's per-note phase clones
    (`arpeggio.pitch_seq_phase_split_plan`) run on a file where the
    entry-instrument split or the free-note respell has work. By default the
    plan stands down there (`build._phase_split_displaces_passes`), because
    both passes stand down beside any phase split, and every note attacking
    in a minority state of the global phase counter plays its record's
    majority phase, 1-2 frames off the original's octave steps (I_Ball,
    Shockway_Rider). The entry split does not run beside it, unless
    `pitch_tie_phase` is set as well (Star_Paws); the
    free-note respell does, on the split's clones, so a flagged note keeps
    skipping the attack and the pulse reseed (`pulse_phase` held on
    Shockway_Rider, Saboteur_II, Pandora). Per song and off by default:
    forced on it moves 7 corpus files, instr up on all and a loudness or
    tie column down on some.

    arp_gate_lattice counts the wavetable's steps in the player's own passing
    calls from the note's fetch, behind an entered outer gate whose step is
    not a whole number of our calls (`goatwriter.gate_lattice`, Thrust): the
    nibble arpeggio's halves and the noise tick, and a rise (bit $02) whose
    first step falls inside the note's first row. The arpeggio programs the
    layout's budget cut are laid whole. With drum_note_fall, a drum behind the
    same gate falls on those calls too, through the rests behind it.

    drum_sustain_gate_off gives a drum-flagged record whose envelope
    sustains the drum shape after all -- the gate-off after the tick and the
    pitch fall -- where v0.5.164's sustaining-record rule held the gate and
    the pitch (goatwriter.wavetable._wavetable_entries). The player's drum
    block does both whatever the sustain (Crazy_Comets record 1, `$1A69`:
    `81 80 80 ...`, freq-hi $13 -> $0E). Per song and off by default: heard
    right on Spellbound and Warhawk, and on Crazy_Comets with
    keep_hard_restart. Not adopted where it was not heard (Last_V8_C128_version
    is approved by ear and would move).

    release_held_stored_wave lifts the by-name hold on Commando
    (`stored_wave.HELD`, `past_table_wave.HELD`): its `$68` notes read the
    stored-waveform cells as the nine other players' do, instead of the
    clamp's G#7. Off by default so `Commando.sng` stays the byte-exact
    fixture; presets.json sets it for the corpus rip only (user decision
    2026-10-31). Measured at -t 180 --sound: melody 97% -> 100%, pitch and
    seq 95% -> 100%, loud -0.0003 on both subtunes.

    stored_wave_steps makes a stored-wave note's relative wavetable steps read
    the table where the PLAYER does. A `$68` note lands on the voices'
    stored-waveform cells, and its row carries the entry nearest that
    frequency; the player's arpeggio step still reads `table[index - nibble]`
    from the BYTE (Proteus `$0BEB SBC #nibble` on 104: entry 89, `$B9C8`),
    where a relative wavetable step added to the stand-in reads an entry
    `index - stand-in` lower (56, `$1BA2`). The row is recorded in
    `det.top_cols` as a stored-wave row and `past_table_wave` points it at a
    copy of its wave program with those steps absolute. Per song, off by
    default.

    past_table_vibrato plays the global-triangle vibrato of a note whose
    byte lies past the frequency table: the player's step is `freq(n+1) -
    freq(n)` read off whatever follows the table (Crazy_Comets `$7F`:
    `$37FF`, one-sided), which no speed-table vibrato holds, so the note
    row points at a portamento program in the wavetable
    (`past_table_vibrato`). Constant cells only, one play call a frame.
    Per song, off by default.

    keep_hard_restart overrides `no_hard_restart` for one song: every
    instrument keeps Goattracker's hard restart (gatetimer bit $80 clear),
    which writes `adparam` ahead of each note and lowers the envelope's rate
    period before the gate rises. The original's player does the same with
    $0000 (36 of 89 originals, ~every note): without it a drum releasing
    on a slow R into a short note's attack meets the SID's ADSR delay and
    the note can fail to sound. Crazy_Comets under drum_gate_off lost
    beats on voice 2 (solo loud_ratio .220 against .738 with this on;
    heard, 2026-10-25). Per song: it costs `adsr` agreement where
    Goattracker's $0F00 is read against the original's $0000.

    rest_park_twin points a `rest_wave_silence` rest that parks on ONE
    instrument with a LOOPING wavetable program at a silent stepping copy of
    that loop instead of the stop program, so the pitch loop the original
    keeps stepping through a rest (I_Ball's instrument 3) keeps stepping, with
    the voice silent (`goatwriter.rest_park.twin_loops`). Needs
    `rest_wave_silence`; inert without it. Off by default: it moves the bytes
    of every file that ships `rest_wave_silence`; per song.

    sfx_drum_bandpass writes the one frame of bandpass the sfx drum's fire
    block sets (`detect.find_sfx_drum_bandpass`) into the filter program of
    each drum record that also carries a filter: the program becomes a loop
    of [blip, restore, sweep] on the drum's own period, so the sweep runs
    through it (`goatwriter.sfx_bandpass_plan`). At -S1, where the accumulator's
    cycle fits the filter table, the program is written frame for frame
    instead and carries the drum's `$D416` write too
    (`goatwriter.filters._sfx_bandpass_exact_block`: Pandora, one record of
    I_Ball). Where the cycle does not fit, the first hits are written that
    way and a relative loop continues them
    (`_sfx_bandpass_prefix_block`: Trans-Atlantic, Nineteen, I_Ball), in the
    rows the later records leave; elsewhere the `$D416` write is not
    carried. Needs `sfx_drum`,
    `filters` and gts5. Off by default: it moves the bytes of the sfx-drum
    files that filter.

    sfx_bandpass_share splits the filter-table rows the prefix blocks may use
    evenly between the drum programs that need them, where each otherwise
    takes every row the later records leave and the first in the table eats it
    (`goatwriter.filters._prefix_share_pool`). Nineteen's step -4 hat took 41
    rows and left the step -3 record behind it the spread loop, which writes
    the note's start cutoff on its first call; shared, each gets four exact
    hits and the relative loop. Needs `sfx_drum_bandpass`; inert without it
    and on a file whose drum records fit the exact block or number one.
    Off by default; per song.

    regrid_full_debt makes `regrid`'s budget pay the whole debt: it counts
    every PLAY of a voice-0 pattern, packed `$D0+n` repeats included, and
    charges only the compensating rows the writer can actually place, so a
    row declined by a full command column carries its debt forward instead
    of vanishing (patterns `_regrid_order`, `_regrid_spots`). Needs `regrid`.
    Off by default because both corrections move the bytes of ten of the -S1
    files that ship `regrid` (measured at 6e467ff), whose adoptions were
    measured under the old budget; per song, hand-adopted like `regrid`.

    regrid_per_play debits each compensating row at the play that delivers
    it rather than charging all of a pattern's plays when the row is bought.
    It walks every play as `regrid_full_debt` does (so it implies that walk)
    and keeps the running ledger, calls delivered minus owed, at or below
    zero at every play boundary (patterns `_regrid_per_play`). Needs
    `regrid`. Off by default, per song: it moves the bytes of every file
    that ships `regrid`, and it is greedy -- Star_Paws is paid 135 of 147.28
    calls a pass against 147 under `regrid_full_debt` (measured at 39b5de2).

    regrid_prepay lets that ledger run AHEAD of the debt, by up to this many
    play calls (0 = never, the rule above byte for byte). A compensating row
    can only be written where a pattern has a clean command pair, and a run of
    plays with none (Star_Paws' patterns 57-64, 31 plays) cannot pay the debt
    it raises, so the conversion runs early until the pattern after it pays it.
    Paying part of that debt in advance, in the patterns before the run, turns
    one early excursion into a smaller early one plus a late one. The pass as
    a whole still never delivers more than it owes, so a looping song does not
    integrate the surplus. Implies `regrid_per_play`'s walk. Needs `regrid`.
    Off by default, per song, with a size that is measured against that
    song's own ledger (patterns `_regrid_per_play`).

    regrid_park pays the whole calls of the debt through ANOTHER VOICE: a
    voice that loops one pattern forever (Star_Paws' voice 1) gets compensating
    pairs in a clone of that pattern, which fire once per loop, evenly, while
    voice 0's schedule pays only the remainder (patterns `_regrid_park`).
    Star_Paws' -12/+1 frame trough goes to -1/+1. Needs `regrid`; inert on a
    song with no such voice (it reaches Star_Paws among the 21 files regrid
    reaches, plus Ricochet). Off by default, per song.

    regrid_park_shift rotates where those pairs sit in the looping voice's
    pattern, by this many rows (`_regrid_park`). The original's extra frame is
    a free-running counter, the pairs are pattern-fixed, and WHICH row they
    take is the phase the long rows land at against the music: Star_Paws'
    evenly spread rows put them 11 beats off the original's, which flipped a
    near-tie in the `hold` column's modal note length. Per song, measured
    (a sweep, not a derivation); 0 = the evenly spread rows. Needs
    `regrid_park`.

    With `regrid_phase` as well, the looping voice carries EVERY long row: its
    orderlist holds one clone per set of rows the original's skip counter
    lengthens, for as many loops as the loop and the schedule need to come
    round, then restarts (patterns `_regrid_phase_park`). No pairs are spread,
    `regrid_park_shift` is unused, and `first_rows` is skipped for that
    subtune, whose schedule already holds the power-on rows. Star_Paws: 127
    loops, every attack of 600 s at the startup lag.

    regrid_phase_passes carries `regrid_phase` past the restart: the skip
    counter runs free, so a later pass takes its long rows elsewhere, and
    voice 0's loop is written out once a pass until the schedule closes, or as
    often as the orderlist and pattern budget take (`regrid_passes`; Pandora).
    On the finished GTS5 bytes, so the first pass is unchanged. Needs
    `regrid_phase`; inert with `regrid_park`. Off by default, per song.

    regrid_passes_first writes those passes before `vibrato_phase` reads the
    rows, not after every pass. The original's vibrato counter runs free, so a
    later pass's notes start at their own phases; written last, the passes
    copy the first pass's phased rows and replay its phases. Every pass after
    `vibrato_phase` then sees the passes too. Inert without
    `regrid_phase_passes`. Off by default, per song (Pandora).

    pass_fill fills each looping orderlist with as much of its next pass as it
    holds and restarts it one lap before its end (`pass_fill`), so the long
    rows, the pitch phases and the vibrato phases of that stretch are read off
    the original's free-running counters and are not the first pass's again.
    For a loop of more than half an orderlist, which `regrid_phase_passes`
    cannot write out twice (Bangkok_Knights: 600 s aud .9378 -> .9461). The
    first pass keeps its rows. Beside `phase_split_over_passes` and
    `pitch_tie_phase` a short loop fills the orderlist with more than one
    further pass (Thundercats' voice 0: 2.8 laps). Not on a song with `$FE nn` tempo steps. Off by
    default, per song.

    regrid_unshare_rest gives voice 0 its own copy of every rest-only pattern
    it shares with another voice, before the budget runs. The compensation is
    written only into patterns voice 0 alone plays (`exclusive`), so a rest
    pattern all three voices open on carries none, and a long rest in voice 0
    accrues the original's fractional row with nothing to pay it (Nineteen:
    pattern 0, 32 rows, a 21-second rest, the song runs 9 frames early, then a
    24-call burst in pattern 24). Needs `regrid`. Off by default, per song.

    regrid_floored also pays an EXACT row that the tempo had to floor. A row
    of p/q frames is p calls at `-Sq` and nothing at a multiplier q does not
    divide: Knucklebusters packs at `-S3` for its start subtune (7/3), and
    subtune 2 (17/8 frames, an outer counter of 16) is 6.375 calls, emitted as
    6 -- 1/17 fast, `drift` -58.8 per 1000. Without the flag `regrid` pays only
    a row `effective_frames` DECLINED. Needs `regrid`. Off by default, per song.

    A COMPILATION -- several players behind an init/play dispatch
    (`detect.find_players`) -- converts subtune 0 from the first player as
    before, then appends each further player's own conversion as the next
    subtune. See `_append_players`. `sid_path` may also be an already-loaded
    `SidFile`, which is how each player's view is converted.
    """
    if testbit_firstwave:
        aligned_firstwave = True
    if aligned_firstwave:
        no_test_restart = False
        named_firstwave = False
        gate_off_firstwave_instruments = tuple(sorted(
            set(gate_off_firstwave_instruments)
            | set(range(1, GT_TEMPO_INSTRUMENT))))
    elif named_firstwave:
        gate_off_firstwave_instruments = tuple(sorted(
            set(gate_off_firstwave_instruments)
            | set(range(1, GT_TEMPO_INSTRUMENT))))
    opts = {k: v for k, v in locals().items() if k not in ("sid_path", "log")}
    if drum_alt_sweep:
        # `drum_alt_sweep` is `drum_alt_fall` without the wavetable headroom
        # `attack.ALT_FALL_HEADROOM` holds back, so it is taken only where the
        # plain conversion leaves `DRUM_ALT_SWEEP_ROOM` rows free: W_A_R's
        # table is at 254 of 255 rows plain, and with the fall the five note
        # rows past it lost their pinned copy (pitch 100% -> 96%, two A-7
        # notes sounding G#7). W_A_R_Preview leaves 114.
        plain_opts = dict(opts, drum_alt_sweep=False)
        # The room is read without the phase classes: that pass runs on the
        # finished file and takes only what is left, so counting its rows
        # declined the sweep on W_A_R_Preview (251 of 255 with them) and
        # flattened its drum's `$F2` slide.
        plain = convert(sid_path, log=lambda _m: None,
                        **dict(plain_opts, vibrato_phase=False))
        if GT_MAX_TABLELEN - len(_parse_song(plain).tables[0]) \
                < DRUM_ALT_SWEEP_ROOM:
            log(f"Drum alt sweep..........: declined, the plain wavetable "
                f"leaves under {DRUM_ALT_SWEEP_ROOM} rows")
            return convert(sid_path, log=log, **plain_opts)
    if (_gw_skydive.CARRY_VIBRATO and _gw_skydive.CARRY_BUDGET is None
            and not isinstance(sid_path, SidFile)):
        again = _convert_with_carry_room(sid_path, log, opts)
        if again is not None:
            return again
    sid = sid_path if isinstance(sid_path, SidFile) else load_sid(sid_path)
    log("------------------------------------------------------SID INFO---")
    log(f"SID Name....: '{sid.name}'")
    log(f"SID Author..: '{sid.author}'")
    log(f"SID Released: '{sid.released}'")
    log(f"SID Loadaddr: ${sid.load_addr:X}")
    log(f"SID Subtunes: ${sid.subtunes:X}")
    if sid.relocation is not None:
        r = sid.relocation
        log(f"SID Relocates: ${r.src:X}-${r.src + r.length - 1:X} "
            f"-> ${r.dst:X} at init")

    log("-----------------------------------------------------SEARCHING---")
    sid, det = _detect_tables(sid, log, engine)
    det.drum_gate_off = drum_gate_off
    det.drum_sustain_gate_off = drum_sustain_gate_off
    det.release_held_stored_wave = release_held_stored_wave
    det.stored_wave_steps = stored_wave_steps
    det.drum_long = drum_long
    det.drum_long_outlast = drum_long_outlast
    det.drum_fall_loop = drum_fall_loop
    det.drum_held = drum_held
    det.drum_split_tick = drum_split_tick
    det.wobble_copy_depth = wobble_copy_depth
    det.phase_split_over_passes = phase_split_over_passes
    det.set_step_exact = set_step_exact
    det.pitch_seq_laps = pitch_seq_laps
    det.filter_strike_lag = filter_strike_lag
    det.filter_priority = filter_priority
    det.drum_alt_fall = drum_alt_fall
    det.drum_alt_sweep = drum_alt_sweep
    det.arp_gate_lattice = arp_gate_lattice
    if not voice_arp:
        # The reading stays in the log; only its emission is per song.
        det.voice_arp_interval = det.voice_arp_mask = -1

    log("--------------------------------------------------------STATUS---")
    if not det.can_convert:
        raise UnsupportedSidError("NO HUBBARD PLAYER DETECTED, CAN'T CONVERT")

    log("*** HUBBARD PLAYER DETECTED, CONVERTING ***")
    log("----------------------------------------------------CONVERTING---")

    raw_transposes: List[dict] | None = [] if fold_transpose else None
    # Unconditional, like the terminators they come from: `$FE nn` is a tempo
    # change the player really makes, and dropping it plays the rest of the
    # tune at the tempo its init happened to set. Only one corpus player has
    # the command at all (detect._find_track_terminators), so this is empty
    # for every other file and the pass below never runs.
    raw_tempos: List[dict] = []
    subtune_census: List[Dict] = []
    tracks = convert_tracks(sid, det, log, raw_transposes, raw_tempos,
                            subtune_census)
    # These three all read orderlists that are still in Hubbard numbering, so
    # they need the dialect's command boundary rather than Goattracker's.
    floor = command_floor(det.read_track_version, det.track_fd_transpose)
    check_detection_sound(tracks, det.pattern_used, log, floor)
    # Read while the orderlists still name the player's own patterns.
    two_row = (read_two_row(sid, det, tracks, floor)
               if drum_two_row and effects else None)
    # After the soundness check, which counts a reference above pattern_used as
    # dangling -- and every variant this adds is one, by construction. Before
    # `played`, so the variants are what pruning keeps rather than what it
    # drops.
    variants = (fold_transposes(sid, det, tracks, raw_transposes, log,
                                slides, status_bit6)
                if fold_transpose else [])
    # Beside fold_transposes rather than inside convert_tracks: both walk the
    # orderlists for a per-pattern fact the patterns alone cannot supply, and
    # both need this call's own `slides`/`status_bit6` -- the grammar the
    # instrument-indexed transpose's entry state is read under is the grammar
    # convert_patterns will actually decode each pattern with, not a
    # convert_tracks-time guess at every reading the player admits. See
    # tracks.instrument_transposes.
    if det.instr_transpose >= 0:
        det.instr_entry_transposes = instrument_transposes(
            sid, det, tracks, log, slides=slides, status_bit6=status_bit6)
    played = referenced_patterns(tracks, floor)
    # Decided before the patterns are built, because it sets how many rows
    # each event becomes -- and it is only ever anything but 1 for the
    # command-table dialect, so no other file's output can move.
    det.frames_per_row = cmdtable_frames_per_row(sid, det, played)
    # The pattern data column holds one byte, and a slide step is sixteen. In a
    # GTS5 file the column ends up a 1-based *index* into the speed table
    # anyway (gplay.c:740), so let the decoder write that index directly and
    # keep the steps themselves at full width here -- see patterns._step_index.
    #
    # Only where every non-zero portamento column can have come from the slide
    # branch: the classic grammar, with the two-byte fetch honoured. Without
    # the fetch the column is the old packed value and must stay one, and the
    # digi and cmdtable grammars build their columns elsewhere. A GTS2 file
    # keeps the packed value too, because its loader reads that column as the
    # value (gsong.c:311-321) and there is no stored table for an index to
    # name.
    #
    # The digi grammar qualifies on the same terms: its $82 effect is the only
    # thing that puts a non-zero value in a portamento column, and it needs no
    # separate fetch flag -- the operands are part of the command.
    slide_steps: list | None = None
    if fmt != FORMAT_GTS2 and slides and (
            (det.slide_operand and det.pattern_dialect == "classic")
            or det.pattern_dialect == "digi"
            or (det.pattern_dialect == "cmdtable" and det.cmd_slide >= 0)):
        slide_steps = []
    # The interleaved engine's `$83` semitone arpeggio (patterns.ILV_ARP).
    # A list rather than a flag because the decoder collects the distinct
    # `(record, operand)` pairs into it and emits their INDEX; the wavetable
    # row is not known until `build_sng` lays the table out. None on every
    # other dialect, so nothing else can grow a command column.
    # `arpeggio_default` (`--arpeggio-default`): the same arpeggio cell as `$83`,
    # but filled by the player from the record's own byte +10 at every note
    # start (ilv_arp_default.py), so it needs no command in the pattern.
    pattern_arps: list | None = None
    if ilv_start_cutoff and filters and det.pattern_dialect == "ilv":
        det.ilv_cutoff_cmd = _gw_filters.ilv_start_cutoff_command_records(
            sid, det, played)
        if det.ilv_cutoff_cmd:
            log(f"ILV start cutoffs.......: record(s) "
                f"{sorted(det.ilv_cutoff_cmd)} start every note on $87")
    if ((arpeggio or arpeggio_default or det.ilv_cutoff_cmd)
            and det.pattern_dialect == "ilv"):
        pattern_arps = IlvArps(
            commands=arpeggio,
            defaults=ilv_default_arps(sid, det) if arpeggio_default else None,
            start_cutoff=det.ilv_cutoff_cmd)
    # The command-table engine's `$82` chord (h2g/cmd_chord.py): read per
    # note by walking the three orderlists in the player's own frame order,
    # because the counter it steps is global. It rides on `effects`, the
    # switch every other player effect this writer emits rides on, and uses
    # the same `arps` route as the interleaved `$83` -- the two dialects never
    # meet in one file. Off the dialect, or without the shape, nothing moves.
    if effects and pattern_arps is None and det.pattern_dialect == "cmdtable":
        chord = find_cmd_chord(sid, det)
        if chord is not None:
            origin = {det.pattern_used + 1 + j: v[0]
                      for j, v in enumerate(variants)}
            det.cmd_chord_bare = {}
            notes = chord_note_cycles(sid, det, chord, tracks, floor, origin,
                                      det.cmd_chord_bare)
            det.cmd_chord_notes = {
                i: {k: (cycle, voice, record,
                        record_intro(sid, det, chord, record, voice),
                        chord.intro_frames)
                    for k, (cycle, voice, record) in per.items()}
                for i, per in notes.items()}
            if det.cmd_chord_notes:
                pattern_arps = []
                log(f"Chord arpeggio..........: ${0x80 + chord.cmd:02X} a b, "
                    f"{sum(len(p) for p in notes.values())} note(s) in "
                    f"{len(notes)} pattern(s)")
    instr_base = 1 if compact_instruments else 2
    # The bounds pulse engine's phase walk (below, beside the triangle
    # engine's) needs the note byte's bit 7 carried out of the decoder per
    # row, and the request changes the dedup key -- so it is made only
    # where that walk is going to run: the option on, the engine present
    # with its reseed test in the spelling the sim was validated on, and a
    # record that sweeps. `pulse_phase_sims` (the triangle engine) returns
    # nothing on these files, and vice versa, so the two never both apply.
    phase_lead = 0 if compact_instruments else 1
    # `pulse_tie_hold`: the bounds engine's one-frame hold on a tie's row
    # fetch, re-aligned on a later hold row (`collect_pulse_phases`'
    # `tie_hold`). It needs the same walk, so it runs it -- and only for
    # the ties (`notes=False`) where `pulse_phase` is off -- on a player
    # whose fetch path is read to skip the sweep
    # (`detect.pulse_fetch_skips_sweep`). A file without that shape takes
    # exactly the bytes it takes without the option.
    tie_hold_on = bool(pulse_tie_hold and pulse and det.pulse_bounds >= 0
                       and det.pulse_tri_hi < 0
                       and pulse_reseed_gated(sid)
                       and pulse_fetch_skips_sweep(sid))
    bounds_sims = (pulse_bounds_sims(sid, det, phase_lead)
                   if (pulse_phase or tie_hold_on) and pulse
                   and det.pulse_bounds >= 0
                   and det.pulse_tri_hi < 0
                   and (pulse_reseed_gated(sid)
                        or det.pattern_dialect == "ilv")
                   else {})
    # A note byte past the table that lands on the per-voice stored-waveform
    # cells sounds what voices 0 and 1 hold at that moment -- read by walking
    # the orderlists, which are still in Hubbard numbering here, under the
    # grammar convert_patterns decodes with. Not an option: it is what the
    # player does. Commando is held out by name (stored_wave.HELD).
    #
    # Since the pitch is the OTHER voices' state, two orderlist positions
    # naming one pattern can sound it differently; each such position gets
    # a copy numbered after fold_transposes' variants, and the orderlist
    # byte is rewritten here, after `played` -- a copy is appended like a
    # variant, never pruned, and its source stays referenced by the
    # positions that kept the majority.
    wave_notes, wave_copies = stored_wave_copies(
        sid, det, tracks, det.pattern_used + 1 + len(variants), floor, log,
        slides=slides, status_bit6=status_bit6)
    # Only where `rest_wave` has records to exempt (IK+): the rest's parked
    # `$08` survives or not by the record standing, which is the voice's
    # state at that orderlist position and so is decided per position, with
    # a pattern copy per class. After the waveform-state copies, whose
    # numbers it follows.
    rest_copies: List[tuple] = []
    exempt = (rest_wave_rewrite_records(sid, det)
              if rest_wave_silence and det.rest_silence_kind == "testbit"
              else frozenset())
    det.rest_wave_exempt = exempt
    if exempt:
        first_pattern = det.pattern_used + 1
        origin = {first_pattern + j: v[0] for j, v in enumerate(variants)}
        origin.update({first_pattern + len(variants) + j: c[0]
                       for j, c in enumerate(wave_copies)})
        det.rest_entry_records, rest_copies = rest_entry_records(
            sid, det, tracks, log, slides=slides, status_bit6=status_bit6,
            exempt=exempt,
            first=first_pattern + len(variants) + len(wave_copies),
            limit=floor, origin=origin)
    # The `$FD nn` players leave the notes of some records untransposed
    # (transpose_exempt.py); a pattern copy per (pattern, transpose) lowers
    # those notes so Goattracker's own addition brings them back. After the
    # other copies, whose numbers it follows. Empty on every other file.
    det.transpose_exempt = exempt_records(sid, det)
    exempt_copies = exempt_transpose_copies(
        sid, det, tracks, log, slides=slides, status_bit6=status_bit6,
        instr_base=instr_base,
        first=(det.pattern_used + 1 + len(variants) + len(wave_copies)
               + len(rest_copies)),
        limit=floor)
    # ...and the vibrato phase's, for a player whose fetch writes no note
    # (`vibrato_phase.continue_stalls`).
    want_event_rows = bool(pulse_phase and pulse and det.pulse_tri_hi >= 0
                           or vibrato_phase and det.status_continue)
    # `--rest-program-stop`: a bit-6 rest bypasses the wave-program
    # interpreter in the players that carry the branch, so it stops the
    # program (`detect.wave_program_rest_bypass`). Inert without the program
    # itself, and subsumed by the broader `--rest-wave-silence`.
    program_stop = bool(rest_program_stop and wave_program
                        and det.wave_program >= 0 and det.wave_program_gate
                        and wave_program_rest_bypass(sid, det))
    # The note rows that sound an entry 93-95 of the player's table, which
    # Goattracker's note column cannot name (past_table_wave plays them).
    top_cols = det.top_cols
    new_patterns, track_index = convert_patterns(
        sid, det, log, max_rows, terminate_patterns, dedup,
        used=played if prune else None,
        slides=slides, status_bit6=status_bit6,
        variants=variants, steps=slide_steps, arps=pattern_arps,
        rest_instrument=rest_instrument,
        rest_keyoff=rest_keyoff,
        # Only the testbit family parks a waveform; the envelope-zeroing
        # four write none, and a KEYOFF already says what they do.
        rest_wave=((rest_wave_silence or program_stop)
                   and det.rest_silence_kind == "testbit"),
        # ...but *every* one of the 21 zeroes the envelope pair, which is
        # the half a KEYOFF cannot say. See
        # detect._find_rest_silence_envelope.
        rest_envelope=rest_envelope_silence and det.rest_silence_envelope,
        # `--cut-release` on a player that cuts at a note's end also cuts at
        # a REST's end, and the rest rings out until then -- see
        # goatwriter.rest_ring, which finishes what this marks.
        rest_ring=(cut_release and det.envelope_cut
                   and status_bit6 and det.status_bit6 and rest_keyoff
                   and not (rest_envelope_silence
                            and det.rest_silence_envelope)),
        instr_base=instr_base, tie=tie,
        wave_notes=wave_notes, wave_copies=wave_copies,
        rest_copies=rest_copies,
        exempt_copies=exempt_copies,
        # The triangle walk's fetch rows (patterns.collect_pulse_phases'
        # `event_rows`). Unlike `free_rows` the request moves no byte -- the
        # dedup key is left alone -- so it is made wherever that walk can run.
        event_rows=want_event_rows, top_cols=top_cols,
        filter_skip=bool(ilv_filter_resume and filters),
        free_rows=bool(bounds_sims))
    # Captured before reindexing: groups equal header subtune numbers until a
    # split inserts extra ones, and the tempo derivation is per subtune.
    subtunes_before = len(tracks) // 3
    # Resolved before reindexing because that is where the substitution has to
    # happen -- see patterns._apply_orderlist_tempos for why it cannot wait
    # until after packing.
    step_tempos = (orderlist_tempo_values(sid, det, raw_tempos, tempo, skip_gate)
                   if any(raw_tempos) else None)
    # The same changes unrounded, so the part of a row the rounding drops is
    # spent inside each segment's patterns -- see
    # patterns._compensate_fractional_rows.
    step_calls = (orderlist_tempo_calls(sid, det, raw_tempos, tempo, skip_gate)
                  if step_tempos else None)
    # ...and, where each change restarts the gate it reloads, the player's
    # own count instead of the average (goatwriter.restarted_gate_calls).
    step_clocks = (orderlist_tempo_clocks(sid, det, raw_tempos, tempo,
                                          skip_gate)
                   if step_tempos else None)
    # Where the outer gate restarts, in rows, for the EOR toggle's per-note
    # phase (goatwriter.wave_eor): read here because it needs the
    # orderlists in the player's numbering, which reindexing renumbers.
    if (det.wave_eor is not None or gate_held_effects) and step_clocks:
        det.gate_restarts = _gw_wave_eor.gate_restart_rows(
            tracks, track_index, new_patterns, step_clocks, floor)
    # The same walk for the orderlist's `$FD a b`, which rewrites the row
    # clock's own constants (Knucklebusters: skip 6 -> 4 at call 8364): the
    # counter model of `vibrato_phase` follows it (`fd_clock_patches`).
    det.clock_patches = fd_clock_patches(sid, det, tracks, track_index,
                                         new_patterns, raw_tempos, floor)
    # Two spellings (`detect.MASTER_FADE_SHAPE*`): the every-frame write reads
    # the version-0 orderlist, the row-fetch one the version-5 orderlist
    # (pattern bytes only, so a position is the flat index) through the walk
    # that says which positions a fetch ever sees.
    fades = fade_places = None
    if master_fade and det.master_fade is not None:
        # Version 9 is version 0's flat list with `$FE` for a loop; its
        # restore lies past the last position, which only the row placement
        # reaches, so without it the list stays unread.
        versions = (0, 5, 9) if master_fade_fetch_row else (0, 5)
        if det.master_fade_fetch and det.read_track_version in versions:
            walks: dict = {}

            def walk(g):
                starts: dict = {}
                seen = _mf_written(sid, det, tracks, g, det.master_fade[1],
                                   floor, slides, status_bit6, starts=starts)
                walks[g] = (seen, starts)
                return seen

            fades = _master_fade_positions(
                tracks, det.master_fade, floor, walk,
                past_end=master_fade_fetch_row)
            if master_fade_fetch_row:
                fade_places = [_mf_places(m, *walks.get(ti // 3, ({}, {})))
                               for ti, m in enumerate(fades)]
        elif not det.master_fade_fetch and det.read_track_version == 0:
            fades = _master_fade_positions(tracks, det.master_fade, floor)
    # `drum_held` spells a note per play of its pattern cell, so a run of one
    # pattern whose plays land on different clock residues stays written out
    # (`drum_held.literal_runs`) instead of folding into a repeat count that
    # the plan would have to decline. The conditions are `build_sng`'s own.
    keep_literal = None
    if (drum_held and effects and det.effect_drum and pack
            and det.instr_start is not None and det.note_rise is None
            and det.counter_fall is None):
        from .goatwriter import drum_held as _gw_drum_held

        def keep_literal(ti, track, pats):
            return _gw_drum_held.literal_runs(
                sid, det, ti, track, pats,
                lead=0 if compact_instruments else 1)
    tracks = reindex_tracks(tracks, track_index, pack, floor, log,
                            keep_literal=keep_literal,
                            patterns=new_patterns, max_rows=max_rows,
                            tempos=step_tempos, tempo_calls=step_calls,
                            tempo_clocks=step_clocks, fades=fades,
                            fade_places=fade_places,
                            tempo_restarts=(orderlist_tempo_restarts(
                                sid, det, raw_tempos, tempo, skip_gate)
                                if step_tempos else None))
    if step_tempos:
        n = sum(len(m) for m in step_tempos)
        log(f"Orderlist tempo.........: {n} mid-song tempo change(s) from the "
            "track dialect's $FE nn / $FD a b")
    # Unconditional, and before the restart pass: a voice whose orderlist
    # holds nothing but an end marker makes greloc.c skip its whole subtune,
    # and every subtune past the resulting count is never written to the
    # packed .sid at all. That is silent data loss, not a stylistic choice,
    # so it is not gated behind an option.
    ensure_playable_orderlists(tracks, log)
    # After reindexing, so the orderlist bytes and `new_patterns` indices are
    # both Goattracker's; before the restart pass, which reads orderlist
    # lengths this may not change but must not race.
    if initial_instrument and not det.pre_instrument_silence:
        apply_initial_instruments(tracks, new_patterns, det, log,
                                  instr_base=instr_base)
    # Unconditional, and the exact converse of the line above -- which is why
    # the two are mutually exclusive rather than merely ordered. Where the
    # player parks silence in the stored waveform until a voice's first
    # instrument, a note before then sounds NOTHING, so giving the voice an
    # instrument there is precisely the wrong repair. Not gated behind an
    # option because it is a property of the player, measured per build, not a
    # preference: see detect.PRE_INSTRUMENT_SILENCE.
    silence_pre_instrument_notes(tracks, new_patterns, det, log)
    if legal_restart:
        # After reindexing, packing, merging and splitting: those all change an
        # orderlist's length, and whether a restart position is in range is a
        # question about the finished list.
        #
        # `silent_park` hands the pattern table over so a tune that ENDED can
        # be parked on silence rather than looped from the top -- the repair
        # for the length rule, where restart-0 is only the workaround that
        # makes the file packable. It rides on `legal_restart` because it is
        # the same decision about the same byte: without that flag there is no
        # restart position to choose.
        legalise_restarts(tracks, log,
                          new_patterns if silent_park else None,
                          force_park=force_park,
                          # The silent pattern's event starts, beside the
                          # ones convert_patterns entered (only where asked).
                          event_rows=(track_index.event_rows
                                      if want_event_rows else None))
    # Every subtune dropped means the file carries no orderlist at all -- the
    # same refusal the empty-tracks case gets, for the same reason.
    if all(t == DEFAULT_TRACK for t in tracks):
        raise UnsupportedSidError(
            "EVERY SUBTUNE'S ORDERLIST EXCEEDS GOATTRACKER'S LIMIT, CAN'T CONVERT")

    pass_added: dict = {}       # track -> entries `pass_fill` gave it
    if pass_fill and not step_tempos:
        # Before the first pass that reads where a row falls on the player's
        # free-running counters, so all of them read the second pass's rows.
        # Not beside `$FE nn` tempo steps, which are keyed by orderlist
        # position and would not be there on the rows added. More than one
        # further pass only where every pass's bit-$10 notes take their own
        # phase: elsewhere it repeats what the second plays.
        fill_passes(tracks, new_patterns, log, pass_added,
                    laps=phase_split_over_passes and pitch_tie_phase)

    # The laps `pitch_seq_laps` wrote voice 0's loop out for, by track number.
    det.voice_laps = {}
    if (pitch_seq_laps and pitch_seq and regrid and regrid_phase
            and regrid_phase_passes and not regrid_park and not step_tempos):
        # Before the long rows are placed: `write_regrid_passes` copies the
        # finished first pass, and with it the wavetable phase each of its
        # bit-$10 notes was given. Written out here, every pass has rows of
        # its own to the long rows and to the pitch and vibrato phases alike.
        # Voices 1 and 2 keep their place in `build_sng`, which has their
        # instruments' clones to weigh.
        lapped = _gw_arpeggio.pitch_seq_lap_tracks(
            sid, det, tracks, new_patterns, instr_base - 1,
            _instruments_used(det, None, instr_base - 1), log=log,
            keep=set(range(len(tracks))) - {0})
        if len(lapped[0]) > len(tracks[0]):
            stop = tracks[0].index(GT_ORDER_RESTART)
            det.voice_laps[0] = 1 + ((len(lapped[0]) - len(tracks[0]))
                                     // (stop - tracks[0][stop + 1]))
            tracks[0] = lapped[0]

    # The gt2reloc -S factor this tune needs, where it is derivable. The pulse
    # table is stepped per play call, so a sweep written for one call a frame
    # runs at twice its rate under -S2; only the auto path knows the factor.
    multiplier = 1
    group_tempos = None
    pass_bases: dict = {}       # `regrid_phase_passes`: subtune -> its tempo
    # What the player's own speed gate makes a row, per subtune: `group_tempos`
    # before an opening step tempo (`$FE`) rewrites it. The two differ on
    # Rasputin ([4, 4] against [6, 5]); where they do, a row is not the
    # duration counter's unit and the drum sweep's length is not sized by it.
    # See `tracks.start_subtune_row_calls`.
    unit_tempos = None
    # The row length in play calls, for build_speed_table's lost-call
    # compensation. The largest one the file writes, because a pattern shared
    # between two subtunes at different tempos has no single right answer and
    # under-compensating the faster one is the safe direction -- see
    # patterns.build_speed_table.
    row_calls = 0
    # The *shortest* row any subtune writes, for the drum sweep's duration
    # bound. Opposite end of the same spread as `row_calls` and for the
    # opposite reason: that one compensates a rate and wants the safe
    # over-estimate, this one turns a note's length in rows into frames the
    # sweep may occupy and wants the safe under-estimate -- a pattern shared
    # between two subtunes at different tempos is short in the faster one.
    # See goatwriter._drum_duration_steps.
    short_row_calls = 0
    if tempo != "auto":
        resolved_tempo = tempo
        # A forced tempo still gets packed at the factor the file needs, so it
        # needs the same divisor every rate table is encoded against. See
        # _derived_multiplier.
        multiplier = _derived_multiplier(sid, det, skip_gate)
        if multiplier > 1:
            log(f"Call multiplier.........: -S{multiplier} (derived; the "
                f"forced tempo {tempo} is in play calls, not frames)")
    elif det.frames_per_row > 1:
        # gplay.c:494 decrements a value >= 3 and gplay.c:325 makes a row last
        # tempo+1 calls, so for values in this range the command value *is*
        # the number of player calls per row.
        resolved_tempo = det.frames_per_row
        # Same reasoning as the forced branch above. No corpus file reaches
        # this branch today (95 of 95 take the derived path), so it is fixed
        # for the shape rather than for a measured file -- a lesson recorded
        # in one branch is not a lesson in the file.
        multiplier = _derived_multiplier(sid, det, skip_gate)
        log(f"Row length..............: {det.frames_per_row} player calls "
            "(from the note-duration table's common factor)")
    else:
        # Derived per file, per subtune, from the player's own speed gate --
        # see goatwriter.find_song_speeds. Applied here rather than through
        # resolved_tempo because the values differ between subtunes.
        resolved_tempo = None
        groups = len(tracks) // 3
        # A GTS5 file can play a 2-call row (constants.CMD_FUNKTEMPO); the
        # placeholder is resolved by write_funktempo below.
        values, mult, note = derived_group_tempos(sid, det, groups,
                                                  skip_gate,
                                                  funk=fmt != FORMAT_GTS2)
        multiplier = mult
        unit_tempos = list(values)
        # A tempo command at orderlist position 0 *is* that subtune's opening
        # tempo -- the player's init loads the counter from its own table and
        # the voice's first step overwrites it before a row is played. Both
        # writes would otherwise land on row 0 of the song, one from
        # apply_tempo on voice 0's pattern and one from the orderlist pass on
        # voice 2's, and which won would come down to the order gplay services
        # the channels in. Agreeing the two is not a tie-break, it is the
        # reading: Rasputin's subtune 0 opens `$FE 02`, which is 3 frames a
        # row against the table's 2.
        # Only where the numbering still lines up: `step_tempos` is parallel
        # to the tracks as `convert_tracks` emitted them, and a split has
        # inserted groups since.
        if step_tempos and groups == subtunes_before:
            for k in range(groups):
                for v in range(3):
                    if 3 * k + v >= len(step_tempos):
                        continue
                    opening = step_tempos[3 * k + v].get(0)
                    if opening is not None:
                        values[k] = opening
        if groups != subtunes_before:
            # A split subtune shifted the numbering, so per-subtune
            # attribution is unsafe; every group gets subtune 0's timebase.
            values = [values[0]] * groups
            unit_tempos = [unit_tempos[0]] * groups
        # Per subtune in one call, because the values have to be compared with
        # each other: a pattern two subtunes play can carry only one tempo, and
        # writing them one at a time made the later subtune's value the earlier
        # one's clock. See patterns.apply_tempos.
        written = apply_tempos(new_patterns, tracks, values, log)
        group_tempos = list(values)
        rate_paid = []
        scheduled = []      # subtunes whose looping voice carries every long row
        if regrid:
            # The fractional part of a row the tempo cannot express. Only
            # where `effective_frames` DECLINED the exact row -- if it was
            # encodable, the tempo already carries it and compensating again
            # would double-count. See patterns.regrid_tempos.
            deficits = regrid_deficits(find_song_speeds(sid, det), values,
                                       skip_gate, multiplier, regrid_floored)
            rate_paid = [d > 0 for d in deficits]
            if regrid_phase and any(deficits):
                # The extra frames on the ROWS the original puts them on,
                # not spread evenly; see patterns.regrid_phase_tempos.
                def schedule(k, rows):
                    return step_durations(sid, rows) if k == 0 else None

                if pass_added.get(0) and not regrid_park:
                    def unpaired(track):
                        """The plays of voice 0's `track` left without their
                        long rows' pattern."""
                        short: List[int] = []
                        regrid_phase_tempos(
                            [list(p) for p in new_patterns],
                            [list(track)] + [list(t) for t in tracks[1:]],
                            values, schedule, None, multiplier, False,
                            unpaired=short)
                        return short[0]

                    whole = len(tracks[0])
                    tracks[0] = trim_fill(tracks[0], pass_added[0], unpaired)
                    if len(tracks[0]) < whole:
                        log(f"Pass fill...............: track 00 cut back to "
                            f"{len(tracks[0])} bytes, the plays the long rows' "
                            f"patterns reach")
                _, phased = regrid_phase_tempos(
                    new_patterns, tracks, values, schedule,
                    log, multiplier, regrid_park,
                    # Every pass's pairs are placed here (`voice_laps`).
                    **({"near_slide": True} if det.voice_laps else {}))
                for k in phased:
                    deficits[k] = 0.0
                    if regrid_phase_passes and not regrid_park:
                        pass_bases[k] = values[k]
                if regrid_park:
                    scheduled = phased
            if any(deficits):
                regrid_tempos(new_patterns, tracks, values, deficits,
                              multiplier, log, full_debt=regrid_full_debt,
                              per_play=regrid_per_play,
                              prepay=regrid_prepay,
                              park=regrid_park,
                              unshare_rest=regrid_unshare_rest,
                              park_shift=regrid_park_shift)
        if first_rows and groups == subtunes_before:
            # The rows before the gate's first underflow, which are not the
            # cycle's rows; see call_phase.first_row_deltas. After the
            # regrid pairs so the clone carries them, before any pass reads
            # the finished tempo column.
            for k in range(groups):
                if k in scheduled:
                    # The schedule already holds the power-on rows, once; the
                    # clone below sits at the head of the orderlist and would
                    # add them again on every pass.
                    continue
                deltas = first_row_deltas(
                    sid, k, multiplier, values[k],
                    rate_paid=k < len(rate_paid) and rate_paid[k])
                if deltas:
                    first_rows_tempos(new_patterns, tracks, k, values[k],
                                      deltas, log)
        row_calls = max(values) if values else 0
        short_row_calls = min(values) if values else 0
        log(f"Tempo...................: CMD_SETTEMPO "
            f"{sorted(set(values))} in {written} pattern(s) ({note})")
        if mult > 1:
            log(f"*** TUNE TICKS FASTER THAN ITS ROWS CAN PLAY AT 1x -- PACK "
                f"WITH gt2reloc -S{mult} OR IT PLAYS {mult}x TOO SLOW ***")
    if resolved_tempo is not None:
        if not GT_MIN_TEMPO <= resolved_tempo <= 0x7F:
            raise ValueError(
                f"tempo must be {GT_MIN_TEMPO}..127 (Goattracker reads 0 and 1 "
                f"as funktempo, gplay.c:325), got {resolved_tempo}")
        # CMD_SETTEMPO 2 plays 3 calls (gplay.c:494 decrements only values
        # >= 3, and tempo 2 reloads the tick to 2), so a forced 2 is a 3-call
        # row to everything that reads one. Only the derived path's
        # CMD_FUNKTEMPO placeholder is a real 2-call row (write_funktempo), and
        # row_calls == 2 compensates as one (patterns._scaled_step).
        calls = max(resolved_tempo, TEMPO_FASTEST_STEADY)
        row_calls = calls
        short_row_calls = calls
        apply_tempo(new_patterns, tracks, resolved_tempo, log)
        group_tempos = [calls] * (len(tracks) // 3)

    # The outer counter's reload, where the player has one. A call it skips is
    # a call our wavetable steps anyway, so a duration read out of that player
    # in *its* working calls occupies (O + 1) / O of ours -- see
    # goatwriter._gate_calls. **Not conditional on `--skip-gate`**, which is
    # about how long a *row* lasts: a wavetable entry lasts a play call, a play
    # call is a frame at -S1 whatever the tempo says, and the mechanism it
    # encodes lasts a number of the original's frames. The two stayed separate
    # when v0.5.267 gave Ninja -- the file that used to demonstrate the
    # difference -- a readable inner gate: the row correction and the table
    # correction are the same ratio applied to different quantities.
    gate_skip = outer_gate_skip(sid)

    # Last, so it sees every command any earlier stage emitted. It rewrites the
    # data column in place, so nothing downstream may read it as a value again.
    scaled = 0
    if fmt != FORMAT_GTS2:
        speed_table = build_speed_table(new_patterns, multiplier, slide_steps,
                                        row_calls)
        # Only the derived path writes the placeholder; a forced tempo of 2
        # keeps meaning what CMD_SETTEMPO 2 means (3 calls).
        if resolved_tempo is None:
            write_funktempo(new_patterns, speed_table, log)
        # Every stored step is the divided one, so at -S2 and above the count
        # of scaled slides is the count of entries.
        scaled = len(speed_table) if multiplier > 1 else 0
    else:
        speed_table = []
        if multiplier > 1:
            # A GTS2 file has no table: the pattern column is the parameter, so
            # the count is of columns rather than of distinct steps.
            scaled = scale_portamento_data(new_patterns, multiplier)
    if log and speed_table:
        log(f"Speed table entries.....: {len(speed_table)}")
    if log and multiplier > 1:
        log(f"Per-call rates..........: {scaled} slide step(s), the drum sweep "
            f"and the rise divided by {multiplier} for the -S{multiplier} call "
            f"rate (siddump cannot see this, siddump.c:309/325)")
    # Read after every stage that can move a note or an orderlist entry, and
    # from the finished pair, because it is a *safety* bound: the drum sweep's
    # depth is chosen from the lowest pitch each instrument actually plays, and
    # a bound taken before splitting/packing/transpose-folding would describe
    # patterns that are no longer the ones being written. See
    # goatwriter._drum_steps_safe.
    # ------------------------------------------------------------------
    # Pulse phase: open each note of a free-running sweep on the duty cycle
    # the player's accumulator holds at that moment, via CMD_SETPULSEPTR.
    # The walk and the clone discipline live in patterns.py, the simulator
    # and the table in goatwriter.py; the table is built HERE, before the
    # patterns are patched, because the commands name its entry indices.
    # Multispeed files were declined until the gate below was lifted. **THE
    # REASON WAS NO LONGER "UNMEASURED":
    # THE SWEEP STEPS PER FRAME, MEASURED AT v0.5.460, three ways that agree.**
    # This comment used to say the per-call/per-frame question "has not been
    # measured, and a wrong reading there would be silent". It is measured:
    #
    # * `PULSE_TRI_SHAPE` opens `AND #$1F / DEC counter,X / BPL skip` -- a
    #   per-voice countdown reloaded from the rate byte's low five bits,
    #   sitting in the play routine's body, so its unit is one ENTRY to that
    #   routine.
    # * Of the 11 corpus files carrying this engine above `-S1`, **10 declare
    #   VBI** and only Battle_of_Britain declares CIA -- so the routine is
    #   entered once per displayed frame, and the `-S` factor is a property of
    #   what `gt2reloc` packed on OUR side. Same rule as `_measure` tracing
    #   every original at `-m1`.
    # * Pulse-width change gaps in the ORIGINALS at `-m1` come from the same
    #   alphabet on the `-S2` files as on the `-S1` controls; were those
    #   originals entered twice a frame their gaps would be halved.
    #
    # So `_pulse_tri_program`'s division by `multiplier` is RETRACTED, see
    # the RETRACTED block below; the actual divisor is calls per ORIGINAL
    # tick, `multiplier * (O+1) / O` under an outer gate, implemented in
    # `goatwriter._tri_speed`. The gate was NOT protecting against a wrong rate
    # unit.
    #
    # **RETRACTED (2026-10-03): "THE SWEEP STEPS PER FRAME, MEASURED AT
    # v0.5.460, three ways that agree"**, and with it "So
    # `_pulse_tri_program`'s division by `multiplier` is the correct
    # treatment rather than a guess". Only the ENTRY half above survives
    # (VBI: the routine is entered once a displayed frame). The triangle
    # engine's counter steps once per ORIGINAL TICK -- a play call that
    # passes the player's outer gate (`goatwriter.PulsePhaseSim`, walked on
    # that clock below) -- and the GT pulse speed is divided by our calls a
    # tick, `multiplier * (O+1) / O` under an outer gate
    # (`goatwriter._tri_speed`): Game_Killer's packed ramp 225 -> 198 a
    # frame against the original's 200. A gate the TRACK reloads
    # (Rasputin's `$FE nn`) has no one O: each record gets the clock it
    # sounds at, time-weighted (`goatwriter.track_set_tick_ratios`), and the
    # notes that clock misses by more than 7% sound a clock-class clone
    # (`goatwriter.tri_clock`, built last). The intermediate "per CALL"
    # reading was itself a pairing slip. See docs/LESSONS.md's two
    # RETRACTED sections for "THE SWEEP STEPS PER FRAME" and the 2026-10-03
    # entry after them.
    #
    # **THE `multiplier == 1` GATE THAT USED TO SIT HERE IS LIFTED (after 24b9f1d).**
    # It was kept past that measurement for a different and measured reason,
    # written down in `tests/test_pulse_phase.py`: lifting it reaches three
    # VBI multispeed files, and **Rasputin's conversion then did not PACK** --
    # gt2reloc refused it with no table error and 126 patterns against a
    # limit of 208. The cause, found at 24b9f1d, is greloc.c's `packpattern()`
    # returning -1 past 256 packed bytes a pattern: CMD_SETPULSEPTR on 785
    # note rows, plus the vibrato commands `_vibrato_command_pass` adds
    # afterwards, took four of Rasputin's 127-row clones to 264-270. The
    # repair is `goatwriter.budget_pulse_phase_commands`, run in `build_sng`
    # on the FINISHED rows (a budget on the plan here measured nothing to
    # drop -- the vibrato pass is what crosses the line), and with it the
    # file packs. Of the other two, Game_Killer gains `pulse_phase` and
    # One_Man_and_his_Droid moves bytes and no number; `tests/test_pulse_phase.py`
    # and `tests/test_pattern_budget.py` pin the lifted gate, the budget and
    # Rasputin's pack.
    #
    # **AND THE GATE WAS NOT THE ONLY THING DECLINING THESE FILES**, which was
    # not previously known: with the condition lifted, only 3 of the 10 VBI
    # carriers are reached at all. The other 7 are Devils_Galop, both Last_V8s,
    # Master_of_Magic, Monty_on_the_Run, Phantoms_of_the_Asteroid and
    # Thing_on_a_Spring.
    #
    # **THIS COMMENT USED TO SAY THEY WERE DECLINED BY `group_tempos` OR BY
    # `pulse_phase_sims` RETURNING NOTHING. THAT IS WRONG ON BOTH HALVES, FOR
    # ALL SEVEN (measured v0.5.467).** Every one of them arrives here with a
    # non-empty `group_tempos` (1 to 4) AND a non-empty `sims` (2 to 8) -- and
    # several carry MORE sims than the three that succeed, which have 1, 2 and
    # 2. Neither of the first four conditions is what refuses them. They die
    # at the two AFTER, and the converter already logs which:
    #
    # * **`collect_pulse_phases` returns no plan (3 files)** -- Devils_Galop,
    #   Monty_on_the_Run, Thing_on_a_Spring. Cause, in its own words: *"a
    #   record sounds on two voices of subtune N; the accumulator is shared
    #   and the plan declines the subtune"* (Monty on subtunes 0 and 2,
    #   Thing_on_a_Spring on 0, Devils_Galop on 1). That is the player's one
    #   pulse accumulator per record, not a table limit -- a real refusal,
    #   and correct.
    # * **`build_pulse_phase_table` used to return no table for these 4
    #   files** -- both Last_V8s, Master_of_Magic, Phantoms_of_the_Asteroid.
    #   Cause: the pulse table OVERFLOWS. *"PULSE PHASE NEEDS 130 TABLE ROWS
    #   FOR INSTRUMENT 7"* (both Last_V8s), 112 rows for instrument 14
    #   (Master_of_Magic), 70 for instrument 17 (Phantoms) -- against
    #   `GT_MAX_TABLELEN`. This one was a CAPACITY limit rather than a
    #   musical refusal (see task
    #   pulse-phase-table-has-no-exhaustion-instrumentation): the function
    #   now falls a record whose phase set will not fit back to a static
    #   width, then to pointer 0, and only returns None where NOTHING
    #   survives -- so these four now ship a partial table (logged as
    #   dropped/silent counts) instead of losing the whole expansion,
    #   PROVIDED at least one sweeping record's phase plan still fits.
    #
    # So the two causes are unequal: a shared accumulator is the player and
    # stays a real refusal; a full table is our encoding and now degrades
    # gracefully instead of failing outright.
    #
    # **RETRACTED (the lockstep triangle walk): "That is the player's one
    # pulse accumulator per record, not a table limit -- a real refusal,
    # and correct" and "a shared accumulator is the player and stays a real
    # refusal".** The accumulator is shared, but the walk can follow it:
    # rows are synchronous across a group's voices, so
    # `patterns._walk_triangle_group` steps every voice's record tick by
    # tick in the player's order (X = 2, 1, 0) and a record two voices sweep
    # is stepped by both. No subtune or voice is declined for sharing any
    # more. Under forced `pulse_phase` the six files it declined move --
    # Chimera, Devils_Galop, Human_Race, Monty_on_the_Run, Ninja,
    # Thing_on_a_Spring -- and nothing else (tests/test_triangle_lockstep.py
    # has their widths against the originals); under shipped presets none
    # does, since none of the six ships the flag.
    #
    # 5_Title_Tunes, the measured case for the emission itself, is -S1.
    # ------------------------------------------------------------------
    # **THE GATE ADMITS BOTH SWEEPING ENGINES.** `det.pulse_tri_hi >= 0` is
    # the triangle engine, whose walk this comment block is about;
    # `det.pulse_bounds >= 0` is the per-record-bounds engine (Saboteur_II,
    # Food_Feud -- 42 preset files), whose accumulator is per voice and
    # RESEEDED at every note without bit 7 in its note byte, so its walk is
    # driven by `free_rows` (the bit, carried out of `convert_patterns`
    # above and extended to the later passes' pattern copies by
    # `inherit_free_rows`) and plans a command only on the notes that
    # free-run. See goatwriter.PulseBoundsSim for the reading and
    # patterns.collect_pulse_phases for the two engines' walk. `bounds_sims`
    # is empty where the option is off, the engine absent, or the player's
    # reseed test is not the spelling the rule was validated on
    # (`pulse_reseed_gated`), and then this arm is the triangle engine's
    # alone, exactly as before.
    pulse_plan = None
    dwell_reading = None
    # What `pulse_phase_spare_laps` writes on the finished song, by voice.
    lap_plans: dict = {}
    lap_window: list = []
    lap_widths: dict = {}
    # `pulse_lo_run`'s reading of the original, laid on the finished song.
    lo_reading = None
    if pulse_lo_run and pulse and group_tempos:
        speeds = find_song_speeds(sid, det)
        groups = len(tracks) // 3
        frames = ([speeds.frames_for(s if groups == subtunes_before else 0)
                   for s in range(groups)] if speeds is not None else [None])
        read = ("the row clock cannot be read" if None in frames else
                read_lo_run(sid, det, multiplier, tracks, new_patterns,
                            frames, group_tempos, inherit_event_rows(
                                new_patterns, track_index.event_rows, None),
                            phase_lead, max(0, getattr(
                                sid, "start_song", 1) - 1)
                            if groups == subtunes_before else 0))
        if isinstance(read, str):
            log(f"Pulse lo run............: {read}; not laid")
        else:
            lo_reading, pulse_lo_phase = read, False
    set_lo_phase(bool(pulse_lo_phase and pulse_phase))
    set_fold_enabled(bool(pulse_lo_phase and pulse_phase))
    if ((pulse_phase or tie_hold_on) and pulse and group_tempos
            and (det.pulse_tri_hi >= 0 or det.pulse_bounds >= 0)):
        lead = phase_lead
        sims = pulse_phase_sims(sid, det, lead) or bounds_sims
        # Needs the triangle ENGINE, not a triangle RECORD: Hunter_Patrol's
        # player has the engine and every record that moves its width is an
        # accumulate one, so `sims` is empty there and the walk is still due
        # (tests/test_pulse_lo_grid.py).
        if (pulse_lo_phase and pulse_phase and det.pulse_tri_hi >= 0
                and not bounds_sims):
            # The accumulate engine's records (`goatwriter.lo_phase`), walked
            # beside the triangle engine's in the same lockstep.
            sims = {**sims, **lo_sims(sid, det, lead, multiplier)}
            if not det.pulse_tri_per_voice:
                # The folded accumulate's records (`goatwriter.lo_fold_phase`),
                # in place of the triangle sims they would otherwise get.
                sims.update(lo_fold_sims(sid, det, lead, multiplier))
        # THE TWO ENGINES' CLOCKS. The bounds engine's sim runs on the
        # original's FRAME clock: our calls a row (the GT tempo), turned
        # into frames by the multiplier (Saboteur_II, -S3: $756 planned
        # where the original held $2B0 before it did). The triangle
        # engine's runs on the original's TICK: a play call that passes the
        # player's outer gate, `frames_for` of them a row -- read off the
        # disassembly at 1dde44a, see goatwriter.PulsePhaseSim. Our tempo,
        # the multiplier and the outer gate's skip all drop out of it:
        # One_Man_and_his_Droid is 2 calls a tick at -S2 (tempo 4),
        # Game_Killer 10 at -S9 (tempo 20, `$0826` skipping a frame in
        # ten), Rasputin 3 at -S2 (tempo 6, an `R` its `$FE nn` moves
        # mid-song). Its per-voice cells and preroll come from the image
        # (`triangle_start`), and a player whose start cannot be read is
        # not walked at all.
        #
        # RETRACTED (the comment this replaces, v0.5.488 to here): "The
        # triangle engine's stays on OUR CALLS -- and that is now a
        # MEASUREMENT ... the onsets place this engine's DEC/BPL counter
        # inside the multispeed core that entry runs `multiplier` times";
        # its 61% was an index slip, and the counter sits behind the outer
        # gate, not inside a multispeed core. Also RETRACTED: "Rasputin and
        # One_Man_and_his_Droid are at chance on BOTH clocks under the same
        # probe -- their originals open notes on buckets the free-running
        # sim never plans (One_Man: every note at $8xx), a model defect,
        # not a clock one." The clock was the first defect on both; the
        # $8xx notes are the ACCUMULATE engine (record 8, rate $07, bit
        # $08: `$1226 LDA $151A / AND #$08 / BEQ`), which the walk
        # correctly never plans. tests/test_pulse_phase.py pins the figures.
        walk_tempos, calls_per_frame, start = group_tempos, multiplier, None
        if sims and not bounds_sims:
            tri = triangle_start(sid, det, lead)
            speeds = find_song_speeds(sid, det)
            groups = len(tracks) // 3
            # Per header subtune while the numbering lines up; a split
            # shifts it, and every group then takes subtune 0's -- the
            # rule `derived_group_tempos`' caller applies above.
            subs = (range(groups) if groups == subtunes_before
                    else [0] * groups)
            frames = ([speeds.frames_for(s) for s in subs]
                      if speeds is not None else [None])
            if tri is None or None in frames:
                log("Pulse phase.............: the triangle player's start "
                    "state or row clock cannot be read; not walked")
                sims = {}
            else:
                walk_tempos, calls_per_frame = frames, 1
                start = [(tri.prefetch(f), tuple(
                    (tri.instruments[x],) + tri.cells[x] for x in range(3)))
                    for f in frames]
        if sims:
            snapshot = [list(t) for t in tracks]
            free_rows = (inherit_free_rows(new_patterns, track_index.free_rows, log)
                         if bounds_sims else None)
            event_rows = (inherit_event_rows(new_patterns,
                                             track_index.event_rows, log)
                          if start is not None else None)
            tie_rows = PULSE_TIE_HOLD_ROWS if tie_hold_on and bounds_sims else 0

            stair = bool(pulse_carry_stair and pulse_phase
                         and not bounds_sims)

            # The anchored voices' second pass, filled by each walk for
            # `pulse_phase_spare_laps`.
            second_passes: list = []

            def walk(tie: int, skip: frozenset = frozenset(),
                     whole: bool = stair):
                second_passes.clear()
                return collect_pulse_phases(
                    new_patterns, tracks, walk_tempos, sims, log,
                    free_rows=free_rows, calls_per_frame=calls_per_frame,
                    tri_start=start, event_rows=event_rows,
                    parity=(parity_records(sid, det, sims, multiplier, lead)
                            if start is not None else frozenset()),
                    tie_hold=tie, notes=bool(pulse_phase),
                    unroll_passes=bool(pulse_phase
                                       and (pulse_phase_passes or whole)),
                    laps=(second_passes if pulse_phase
                          and (pulse_phase_spare_laps
                               or pulse_phase_lap_recut) and not bounds_sims
                          else None),
                    tie_skip=skip, whole_period=whole,
                    lap_ticks=LAP_REACH_TICKS if pulse_phase_lap_recut else 0)

            plan = walk(tie_rows)
            shed: frozenset = frozenset()
            while plan and tie_rows:
                # The ties' phases are extra entries in a table that is
                # already at its limit on some files (Knucklebusters:
                # 255 rows, one instrument losing its entries): a resync
                # that costs a record its sweep is no gain, so the plan
                # stands only where the table keeps every record it keeps
                # without them. A record that does lose its entries is not
                # the table's to lose: its TIES are left unplanned (it keeps
                # the phases its notes ask, as without `pulse_tie_hold`) and
                # the table is laid again for the rest -- Flash_Gordon's
                # instruments 1, 2, 5, 6 and 10 keep their ties' phases
                # where 7, 8, 11 and 15 ask 145, 232 ... rows. Otherwise the
                # walk is taken again for `pulse_phase`'s notes alone, or
                # not at all.
                trial_log: list = []
                trial = build_pulse_phase_table(
                    sid, det, _instruments_used(det, None, lead), pulse,
                    multiplier, plan[0], trial_log.append, lead,
                    prefer_short=(not isinstance(sid, PlayerView)
                                  and len(det.players) >= 2),
                    usage=pulse_usage(tracks, new_patterns, lead))
                if not any("LOSE THEIR PHASE ENTRIES" in m
                           for m in trial_log):
                    break
                kept = ({k[0] for k in trial[2]} if trial else set())
                lost = frozenset(n for n in plan[0] if n not in kept) - shed
                if not lost:
                    # The casualty is a record the plan has no phases for
                    # (its ordinary sweep lost its movement): the rows went
                    # to the record carrying the most phases, so its ties
                    # are the ones left unplanned.
                    left = [n for n in plan[0] if n not in shed]
                    if left:
                        lost = frozenset(
                            {max(left, key=lambda n: (len(plan[0][n]), n))})
                tracks[:] = [list(t) for t in snapshot]
                if not lost:
                    log("Pulse tie hold.........: the pulse table cannot "
                        "hold the ties' phases without costing a record its "
                        "sweep; not planned")
                    tie_rows = 0
                    plan = walk(0) if pulse_phase else None
                    break
                shed |= lost
                log("Pulse tie hold.........: the table cannot hold the "
                    "ties' phases of instrument "
                    + ", ".join(str(n) for n in sorted(lost))
                    + "; their ties are not planned")
                plan = walk(tie_rows, shed)
            if plan and tie_rows:
                # The walk writes out the repeats of every orderlist it
                # walks, written to or not (playback-neutral, but each is
                # bytes of a 255-byte list the passes after this one still
                # grow: Delta's filter loop found no room in the subtune
                # whose voices the resyncs never touched). Only the voices
                # with a write keep theirs.
                written = {ti for (ti, _, _) in plan[1]}
                for ti, kept in enumerate(snapshot):
                    if ti not in written:
                        tracks[ti] = list(kept)
            table = None
            if plan and stair:
                pulse_plan = lay_stair_loops(
                    sid, det, _instruments_used(det, None, lead), multiplier,
                    plan, sims, tracks, new_patterns, walk_tempos, event_rows,
                    start, lead, MAX_PATTERNS, log)
                if pulse_plan is None:
                    # The laps were written for loops that cost no pattern:
                    # walk the orderlists again without them.
                    tracks[:] = [list(t) for t in snapshot]
                    plan = walk(tie_rows, shed, False)
                else:
                    plan = None
            if plan and pulse_dwell and pulse_phase and not bounds_sims:
                begin = (startup_phase(sid, det, multiplier, group_tempos)
                         if skip_gate else None)
                # A record that only ever rises or falls (`lo_phase`,
                # `lo_fold_phase`) keeps the phases its notes ask.
                fixed = {n for n in plan[0] if getattr(
                    sims[n], "FIXED_DIRECTION", None) is not None}
                live = set(plan[0]) - fixed
                if live and (any(sims[n].delay != 1 for n in live)
                             or any(walk_tempos[ti // 3] != 1
                                    for ti, _, _ in plan[1])):
                    # Several ticks a row or a step every few of them: only
                    # read here, laid on the finished song
                    # (`goatwriter.pulse_dwell_ticks`), which the notes'
                    # own phases then leave alone.
                    dwelt = read_dwell(
                        sid, det, multiplier, sims, live, snapshot,
                        new_patterns, walk_tempos, group_tempos, event_rows,
                        lead, PULSE_PHASE_WINDOW_SECONDS,
                        STARTUP_RESET_CALLS + ONSET_CALL
                        + (begin.tempo if begin is not None
                           else default_startup_calls(multiplier)))
                    if isinstance(dwelt, str):
                        log(f"Pulse dwell.............: {dwelt}; not laid")
                    else:
                        dwell_reading = dwelt
                        plan = (({n: plan[0][n] for n in fixed}, [
                            (ti, at, kept) for ti, at, named in plan[1]
                            for kept in [{r: w for r, w in named.items()
                                          if w[0] in fixed}] if kept])
                            if fixed else None)
                else:
                    pulse_plan = lay_dwelling_loops(
                        sid, det, _instruments_used(det, None, lead),
                        multiplier, plan, sims, tracks, new_patterns,
                        walk_tempos, group_tempos, event_rows, lead,
                        MAX_PATTERNS, PULSE_PHASE_WINDOW_SECONDS,
                        lambda orders, laps, events: collect_pulse_phases(
                            laps, orders, walk_tempos, sims,
                            calls_per_frame=calls_per_frame,
                            tri_start=start, event_rows=events),
                        begin.tempo if begin is not None else None, log)
            if (plan and pulse_carry and pulse_plan is None
                    and not bounds_sims):
                pulse_plan = lay_running_loops(
                    sid, det, _instruments_used(det, None, lead), multiplier,
                    plan, sims, tracks, new_patterns, walk_tempos, event_rows,
                    lead, MAX_PATTERNS, PULSE_PHASE_WINDOW_SECONDS,
                    (max(0, getattr(sid, "start_song", 1) - 1)
                     if len(tracks) // 3 == subtunes_before else 0), log)
                if pulse_plan is None:
                    log("Pulse carry.............: not a plan it can say; "
                        "the notes keep an entry each")
            if pulse_plan is not None:
                plan = None          # laid and written: nothing left to place
            if plan and pulse_phase_thin:
                def _rows(ph: dict) -> Optional[int]:
                    """The table rows the builder ships for `ph`, None
                    where it loses a record's entries or cannot fit."""
                    lines: list = []
                    t = build_pulse_phase_table(
                        sid, det, _instruments_used(det, None, lead), pulse,
                        multiplier, ph, lines.append, lead,
                        prefer_short=(not isinstance(sid, PlayerView)
                                      and len(det.players) >= 2),
                        usage=pulse_usage(tracks, new_patterns, lead))
                    if t is None or any(
                            "LOSE THEIR PHASE ENTRIES" in m or "NEEDS" in m
                            for m in lines):
                        return None
                    return len(t[0])
                thin = thin_plan(
                    plan[0], plan[1], _rows, log,
                    span=lambda ti, pos, r: note_span(
                        tracks, new_patterns, ti, pos, r))
                if thin is not None:
                    plan = thin
            if plan:
                phases, writes = plan
                if pulse_lo_phase:
                    # The folded engine's rows go where the notes are.
                    counts: dict = {}
                    for (_ti, _pos, rows_) in writes:
                        for (num_, ph_) in rows_.values():
                            counts[(num_, ph_[0])] = counts.get((num_, ph_[0]), 0) + 1
                    set_fold_weights(counts)
                # A counter-0 note of a held staircase (`Counter0Phase`)
                # opens its first step a tick sooner than the other parity.
                # The table is laid for the slew first, as it always was,
                # and then for the staircase (`goatwriter.held_stairs`)
                # where the walk planned one: its counter-0 notes take keys
                # of their own (`parity_direction`) that enter the table a
                # hold row ahead of their neighbour
                # (`goatwriter.parity_index`), and it ships only if it keeps
                # every record the slew table kept -- a step is two rows
                # where a slew is one a leg.
                parity_to: dict = {}
                stair_phases = None
                if any(getattr(ph, "counter0", False)
                       for (_, _, rows) in writes
                       for (_, ph) in rows.values()):
                    stair_in: dict = {}
                    stair_writes = []
                    for (ti, pos, rows) in writes:
                        mine = {}
                        for r, (num, ph) in rows.items():
                            if getattr(ph, "counter0", False):
                                ph = (ph[0], parity_direction(ph[1]))
                            stair_in.setdefault(num, set()).add(ph)
                            mine[r] = (num, ph)
                        stair_writes.append((ti, pos, mine))
                    stair_phases, parity_to = resolve_parity(
                        sid, det, multiplier, stair_in, lead)
                pulse_args = (sid, det, _instruments_used(det, None, lead),
                              pulse, multiplier)
                # A compilation's further players are appended after this
                # table (`_append_players`, the same gate), so it is laid
                # out as short as the same widths allow.
                build = dict(
                    prefer_short=(not isinstance(sid, PlayerView)
                                  and len(det.players) >= 2),
                    usage=pulse_usage(tracks, new_patterns, lead))
                slew_log: list = []
                table = build_pulse_phase_table(
                    *pulse_args, phases, slew_log.append if parity_to
                    else log, lead, **build)
                if parity_to:
                    stair = stair_log = None
                    if table:
                        stair_log = []
                        with held_stairs(True):
                            stair = _build_stair_table(
                                *pulse_args, stair_phases, stair_log.append,
                                lead, **build)
                    if stair is not None and stair_costs_records(
                            stair, table, build["usage"]):
                        # The full staircase costs records: lay the lean
                        # one (`goatwriter.STAIR_HEAD`) -- only the first
                        # step of an off-chain piece, the rest a slew --
                        # and ship it if it costs none. A rescue, consulted
                        # only where the full one failed, so a file that
                        # ships the full staircase keeps its bytes.
                        lean_log: list = []
                        with held_stairs(True, head=STAIR_HEAD):
                            lean = _build_stair_table(
                                *pulse_args, stair_phases, lean_log.append,
                                lead, **build)
                        if lean is not None and not stair_costs_records(
                                lean, table, build["usage"]):
                            stair, stair_log = lean, lean_log
                    if stair is not None and not stair_costs_records(
                            stair, table, build["usage"]):
                        table, writes = stair, stair_writes
                        slew_log = stair_log
                    else:
                        parity_to = {}
                    for line in slew_log:
                        log(line)
            if plan and table:
                entries, starts, index = table
                if parity_to:
                    index = parity_index(entries, index, parity_to)
                # Seconds one row of each group lasts on the clock the walk
                # ran on (`tempo` calls of `calls_per_frame` per frame, 50
                # frames a second): what ranks the pattern copies by when
                # their notes sound if the table cannot hold them all.
                # A record laid with a lead-in row (`lead_in_records`) takes
                # the pattern slots the other records and the later passes
                # leave.
                # Read as rows before the copies below renumber the
                # positions.
                lap_plans.update(read_lap_plans(
                    second_passes, tracks, new_patterns, index,
                    parity=bool(parity_to), nearest=pulse_phase_lap_recut))
                if lap_plans and pulse_phase_lap_recut:
                    lap_widths.update(read_lap_widths(
                        second_passes, tracks, new_patterns, sims,
                        walk_tempos, start, event_rows))
                if lap_plans:
                    groups = len(tracks) // 3
                    lap_window[:] = window_rows(
                        walk_tempos,
                        [sid.is_cia_timed(g if groups == subtunes_before
                                          else 0) for g in range(groups)],
                        PULSE_PHASE_WINDOW_SECONDS)
                _apply_pulse_phase_late_last(
                    new_patterns, tracks, writes, index, log,
                    late=(lead_in_records(sid, det, lead, multiplier)
                          if pulse_lo_phase else frozenset()),
                    late_reserve=lambda: _slots_after_pulse(
                        sid, det, tracks, new_patterns, pre_note_wave,
                        group_tempos),
                    row_seconds=[max(1, t) / (50.0 * calls_per_frame)
                                 for t in walk_tempos],
                    calls_per_frame=multiplier,
                    first_group=(max(0, getattr(sid, "start_song", 1) - 1)
                                 if len(tracks) // 3 == subtunes_before
                                 else 0),
                    reserve=PULSE_TIE_HOLD_RESERVE if tie_rows else 0)
                pulse_plan = (entries, starts)
            elif pulse_plan is None:
                # Nothing shipped: the expansion collect may have made is
                # playback-neutral but not byte-neutral, and a declined plan
                # must leave the output exactly as it was.
                tracks[:] = snapshot
    set_lo_phase(False)

    set_fold_enabled(False)
    # The `prune` option's own promise, kept past the passes that break it:
    # `convert_patterns` pruned against the RAW orderlists, and every pass
    # since that repoints a position at a copy (tempo, fraction and tie
    # copies, pulse phase) can leave its source unplayed. Last before the
    # writer, after the last pass that rewrites an orderlist; it REBINDS
    # rather than edits (see `drop_unplayed_patterns`).
    if vibrato_phase and det.status_continue and want_event_rows:
        # Read off the orderlists and patterns as they stand, before the prune
        # renumbers the table `event_rows` is keyed to.
        det.continue_stalls = continue_stalls(
            tracks, new_patterns,
            inherit_event_rows(new_patterns, track_index.event_rows, None))
    if prune:
        tracks, new_patterns, dropped = drop_unplayed_patterns(
            tracks, new_patterns)
        if dropped:
            log(f"Pruned {len(dropped)} more pattern(s) the later passes' "
                "copies left unplayed")
    # The original's end routine zeroes `$D418`; the silent park is where that
    # write belongs (`master_fade.park_end_volume`). LAST of every pass that
    # adds or renumbers a pattern -- after the prune above -- because patterns
    # are stored in index order and anything stored after the new pattern
    # moves a byte, which moves sidplayfp's render of the whole tune.
    if park_wave and legal_restart and silent_park and det.stop_zeroes_ctrl:
        _mf_park_wave(tracks, new_patterns, log)
    if master_fade and legal_restart and silent_park and det.tune_end_volume:
        _mf_park_end(tracks, new_patterns, log)
    # `build_sng` changes the tracks and patterns it is given; a phased
    # song is built a second time (below) from these copies.
    pristine = (copy.deepcopy(tracks), copy.deepcopy(new_patterns))
    # The voice-0 loops `write_regrid_passes` will write out, which
    # `pitch_seq_lap_tracks` must not spend (`regrid_passes.pass_tracks`).
    det.regrid_pass_tracks = pass_tracks(
        new_patterns, tracks,
        lambda k, rows: step_durations(sid, rows) if k == 0 else None,
        pass_bases)

    # Where a note's first wavetable call falls in its frame, if this song's
    # startup row is gt2reloc's default (`call_phase.default_onset_position`):
    # the case where `startup` below comes back None. Read BEFORE the build
    # because the wave program lays two-entry opcodes out against it, so a
    # JMP-form gate, whose rows `startup_phase` scores on the finished bytes
    # (`onset_rows`), is predicted on every row and checked after: a song that
    # does get a phase is built again without the position (below). None where
    # a firstwave writes a waveform or an orderlist command moves the grid.
    startup_possible = bool(skip_gate and group_tempos and not step_tempos
                            and not no_test_restart
                            and not real_firstwave_instruments)
    onset_pos = None
    if (multiplier >= 2 and group_tempos and not step_tempos
            and not no_test_restart and not real_firstwave_instruments
            and not (startup_possible and not _call_phase.jmp_gate(sid)
                     and startup_phase(sid, det, multiplier, group_tempos,
                                       None) is not None)):
        onset_pos = _call_phase.default_onset_position(multiplier)
    onset_holder = [onset_pos]
    # What `build_sng` hands the exact vibrato speeds when they wait for the
    # phase classes (`vibrato_phase.exact_speeds_after`); the last build's.
    exact_later: dict = {}

    # The subtunes `row_schedule` wrote, filled by the build.
    scheduled_rows: set = set()

    def _build(tracks, new_patterns, gate_off, log, reserve):
        # Stairs spend pulse rows a compilation's merge needs (see
        # `pulse.STAIR_ENABLED`).
        with _gw_pulse_stair.stair_enabled(
                not isinstance(sid, PlayerView) and len(det.players) < 2), \
                _call_phase.onset_position_scope(onset_holder[0]):
            return _build_sng(tracks, new_patterns, gate_off, log, reserve)

    def _build_sng(tracks, new_patterns, gate_off, log, reserve):
        # The frames each drum record's notes hold the gate (see
        # `goatwriter.drum_unit`): read off the orderlists this build is
        # given, so a rebuilt phased song sees its own.
        det.drum_first_unit = (
            _gw_drum_unit.drum_first_units(sid, det, tracks, new_patterns)
            if drum_gate_off else {})
        return build_sng(sid, det, tracks, new_patterns, log=log, fmt=fmt,
                         speed_table=speed_table, effects=effects,
                         pulse=pulse, multiplier=multiplier,
                         sustain_exact=sustain_exact,
                         no_hard_restart=(no_hard_restart
                                          and not keep_hard_restart),
                         wide_hard_restart=wide_hard_restart,
                         max_hard_restart=max_hard_restart,
                         row_hard_restart=row_hard_restart,
                         hard_restart_frames=hard_restart_frames,
                         no_test_restart=no_test_restart,
                         two_stage=two_stage,
                         voice_two_stage=voice_two_stage,
                         wave_alternate=wave_alternate,
                         instr_voices=instrument_voices(tracks, new_patterns),
                         # Per instrument where the orderlists allow it: the
                         # file-wide `short_row_calls` below caps EVERY instrument
                         # at the fastest subtune's row, including the ones that
                         # never sound in it. Returns {} wherever the attribution
                         # is unsafe, and then the file-wide bound stands.
                         instr_row_calls=_aligned_play_groups(
                             instrument_row_calls(
                                 tracks, new_patterns, group_tempos or [],
                                 # ... and, beside it, the row the START
                                 # subtune plays each at: the drum sweep's
                                 # length.
                                 start_group=_drum_start_group(
                                     sid, group_tempos, unit_tempos)),
                             tracks, subtunes_before),
                         gate_skip=gate_skip,
                         sfx_drum=(SFX_DRUM_STAGED if sfx_drum and sfx_drum_stage
                                   else sfx_drum),
                         wave_program=wave_program,
                         vibrato_command=vibrato_command,
                         cut_release=cut_release,
                         pitch_seq=pitch_seq,
                         filters=filters, vibrato=vibrato,
                         min_notes=min_played_notes(tracks, new_patterns),
                         note_rows=median_played_durations(tracks, new_patterns),
                         note_pitches=played_note_weights(tracks, new_patterns),
                         note_spans=played_duration_histograms(
                             tracks, new_patterns),
                         row_calls=short_row_calls,
                         subtune_row_calls=tuple(group_tempos or ()),
                         compact_instruments=compact_instruments,
                         real_firstwave_instruments=real_firstwave_instruments,
                         gate_off_firstwave_instruments=gate_off,
                         gatetimer_trim=1 if aligned_firstwave else 0,
                         named_firstwave=named_firstwave,
                         testbit_firstwave=testbit_firstwave,
                         pitch_tie_phase=pitch_tie_phase,
                         vibrato_onset=vibrato_onset,
                         vibrato_early_delay=vibrato_early_delay,
                         vibrato_round_up=vibrato_round_up,
                         vibrato_exact_speed=vibrato_exact_speed,
                         vibrato_exact_later=(exact_later if vibrato_phase
                                              else None),
                         lfo_wave=lfo_wave,
                         arps=pattern_arps,
                         pulse_plan=pulse_plan,
                         ilv_filter_routing=ilv_filter_routing,
                         ilv_filter_resume=ilv_filter_resume,
                         tie_restart=tie_restart,
                         tie_pulse_restart=tie_pulse_restart,
                         tie_late_pitch=tie_late_pitch,
                         wave_reserve=reserve,
                         drop_dead_blocks=drop_unnamed_instruments,
                         sfx_drum_bandpass=sfx_drum_bandpass,
                         sfx_bandpass_share=sfx_bandpass_share,
                         master_volume=master_volume,
                         pre_note_wave=pre_note_wave,
                         rest_wave_restart=rest_wave_restart,
                         rest_bounds_reseed=rest_bounds_reseed,
                         release_row=release_row,
                         drum_fall=drum_fall,
                         rest_program_stop=(program_stop
                                            and not rest_wave_silence),
                         rest_park_twin=rest_park_twin,
                         # Where the patterns carry both rest families the
                         # park program zeroes SR and AD on the park's call
                         # (`goatwriter.rest_park.REST_PARK_ENV_PROGRAM`).
                         rest_envelope_park=bool(
                             (rest_wave_silence or program_stop)
                             and rest_envelope_silence
                             and rest_keyoff and det.rest_silence_envelope
                             and det.rest_silence_kind == "testbit"))

    def row_ticks(row_calls):
        # The gatetimer the writer gives a record whose shortest row is this.
        return max(1, (_hard_restart_ticks(
            multiplier, row_calls, wide_hard_restart, max_hard_restart,
            hard_restart_frames) & 0x3F) - (1 if aligned_firstwave else 0))

    def _write_passes(sng, log):
        # The loop's later passes (`regrid_passes`).
        return write_regrid_passes(
            sng, lambda k, rows: (step_durations(sid, rows)
                                  if k == 0 else None),
            pass_bases, multiplier, log, short=passes_short)

    def _assemble(tracks, new_patterns, gate_off, log):
        # Every pass that settles which instrument a row plays walks the
        # orderlists from the instrument the ORIGINAL starts a voice on
        # (`Detection.init_instrument`), not Goattracker's instrument 1.
        # Around every build, the note rise's rebuilds included.
        with _gw_note_passes.entry_instruments_start(
                _gw_note_passes.init_entry_start(det, instr_base)):
            if det.note_rise is None and not drum_held:
                sng = _build(tracks, new_patterns, gate_off, log, 0)
            else:
                # The note rise's per-row programs (`goatwriter.note_rise`) spend
                # the wavetable's free entries, and the past-table split that runs
                # on the finished song spends them too: Crazy_Comets' 117 left it
                # 3 of the 12 it needs, and `tests/test_past_table_split.py` holds
                # that no note row is left on a layout-dependent cell. So a song
                # whose split came up short of wavetable rows is built again with
                # that many held back from the rise (the pass that is only
                # decoration gives way to the one that is a pitch). The drum
                # held noise (`goatwriter/drum_held.py`) spends rows the same
                # way and gives way the same way.
                reserve = 0
                for attempt in range(3):
                    lines: List[str] = []
                    sng = _build(copy.deepcopy(tracks), copy.deepcopy(new_patterns),
                                 gate_off, lines.append, reserve)
                    short = wave_rows_short(sng, sid, det)
                    if triangle_loop:
                        # A looping vibrato is a pitch as well: one depth's
                        # rows cost the rise a few of its spread values.
                        short = max(short, loop_reserve(
                            sng, sid, det, multiplier) - reserve)
                    spent = any(
                        ("wavetable step(s) at" in m
                         and m.startswith("Note rise"))
                        or (m.startswith("Drum held noise")
                            and "wavetable row(s)" in m)
                        for m in lines)
                    if not short or not spent or attempt == 2:
                        break
                    reserve += short
                for message in lines:
                    log(message)
        # A relative wave step past Goattracker's 96 notes reads gt2reloc's
        # orderlist addresses in the packed file, so its pitch moved with the
        # layout. Pinned to what the original reads there. Not an option: it is
        # what the player does. Before the appended players, whose steps belong
        # to another table (past_table_wave).
        sng = pin_past_table_wave_notes(sng, sid, det, log)
        if past_table_vibrato:
            sng = lay_past_table_vibrato(sng, sid, copy.copy(det),
                                         multiplier, log)
        sng = _append_players(sng, sid, det, multiplier, opts, log)
        if drop_unnamed_instruments:
            # Last, on the finished bytes: every pass that writes or renumbers
            # an instrument column (the clone passes included) has run.
            sng = drop_unnamed_instruments_from(sng, log)
        if fmt != FORMAT_GTS2 and group_tempos:
            # After the drop (which renumbers) and the clone passes: a
            # 2-call subtune's gatetimer bound is charged to the records
            # that subtune plays, not to every record in the file
            # (funk_gatetimers). Per-subtune rows are `group_tempos`, the
            # list `instrument_row_calls` was taken from.
            sng = split_funk_gatetimers(sng, group_tempos, row_ticks, log)
        if pitch_lead_tie:
            # On the finished rows and records: which records open on a gated
            # waveform is settled only once every clone pass and the drop
            # have run (pitch_lead).
            sng, _led = lead_ties(sng, log)
        if unison_vibrato_phase:
            # On the finished rows and records, after every pass that writes
            # or renumbers an instrument column; before the startup record,
            # which keeps instrument 63.
            sng = chorus_doubled_notes(sng, sid, det, log)
        if slide_command and wave_program:
            # On the finished rows and records, before the passes that
            # spend what is left of the wavetable (the phase classes) and
            # the ones that clone a record as every other pass left it
            # (goatwriter.slide_command).
            sng = _slide_command_pass(sng, sid, det, multiplier, log)
        if pass_bases and regrid_passes_first:
            # Before the phase classes, which follow the vibrato counter
            # through every pass written out: a pass copied after them
            # replays the first pass's phases.
            sng = _write_passes(sng, log)
        if drum_note_fall and effects:
            # Before the phase classes too: it gives rows of the wavetable up.
            sng = drum_note_falls(sng, sid, det, multiplier,
                                  bool(row_schedule and skip_gate
                                       and group_tempos and not step_tempos),
                                  log)
        if arp_gate_lattice and effects:
            sng = first_rises(sng, sid, det, multiplier, log)
        if vibrato_phase:
            # On the finished rows and records, before the held program
            # (which turns every record's vibrato into rows this reads as
            # events) and before the startup record.
            # The records `prev_class_firstwave` will clone after it are
            # counted on the rows as they stand and left free.
            det.record_reserve = 0
            det.passes_filled = pass_fill and not step_tempos
            # Its shared wavetable programs leave a drum record the program
            # `drum_pre_onset` writes the record's release into.
            det.drums_own = drum_pre_onset
            det.row_reserve = 0
            if drum_pre_onset and effective_gate_skip(sid):
                shared = share_programs(sng, True)
                det.row_reserve = wave_rows(_drum_pre_onset_pass(
                    shared, sid, det, sustain_exact, cut_release, effects,
                    None)) - wave_rows(shared)
            if prev_class_firstwave and sid.name in RESERVE_VERIFIED:
                det.record_reserve = max(0, _phase_record_count(
                    _prev_class_firstwave(
                        sng, group_tempos, multiplier, None,
                        raw_gate_legato=(_wave_program_has_jump(sid, det)
                                         and _wave_program_set_stores(
                                             sid, det))))
                    - _phase_record_count(sng))
            instruments = _phase_record_count(sng)
            det.tie_marks = {}
            sng = phase_classic_vibrato(sng, sid, det, multiplier, log)
            sng = exact_speeds_after(sng, sid, det, exact_later, instruments,
                                     log)
        if vibrato_hold or keyed_records(sid):
            # On the finished rows and records, after every pass that writes
            # or renumbers an instrument column; before the startup record.
            # A song `RECORD_HOLD` names takes the held program on those
            # records alone when the option is off.
            sng = hold_classic_vibrato(
                sng, sid, det, multiplier, log,
                only=None if vibrato_hold else keyed_records(sid))
        if slide_tie_row:
            # On the finished rows, after every pass that reads a tie row
            # (the vibrato and pulse phases): it only rewrites a row 0.
            sng = _slide_tie_rows(sng, group_tempos, multiplier, log)
        # `prev_class_after_dwell`: decided on the laid plays instead.
        class_later = (prev_class_after_dwell and dwell_reading is not None
                       and not dwell_declined)
        if prev_class_firstwave and not class_later:
            # Last of the record/row passes, before the startup record: the
            # clones are made from the records as every other pass left them.
            # The raw-write tail is the `$86`-jump wave-program dialect's
            # (Jason Page's interleaved players); see RAW_GATE_LEGATO.
            sng = _prev_class_firstwave(
                sng, group_tempos, multiplier, log,
                raw_gate_legato=(_wave_program_has_jump(sid, det)
                                 and _wave_program_set_stores(sid, det)),
                sync_from_chip=bool(getattr(det, "voice_laps", None)))
            # The same init frame for the tie clones that pass leaves alone:
            # the predecessor program's own gate-off (goatwriter.tie_gate).
            sng = _tie_gate_off(sng, group_tempos, multiplier, log)
        if rest_late_keyoff:
            # On the finished rows and records: the gatetimer each rest's
            # held instrument carries is final here.
            sng = _rest_late_keyoff(sng, group_tempos, multiplier, log)
        # Before the writer's own gate-offs: the KEYOFFs standing here are
        # the player's rests (goatwriter.pulse_resync).
        rests = (_keyoff_places(sng) if pulse_resync and (release_row
                                                          or pre_note_hr)
                 else None)
        if release_row:
            # Last: later passes key rows by pattern number, and the records'
            # written gatetimers say which instruments the KEYOFF releases
            # (goatwriter.release_row).
            sng = _release_row_keyoffs(
                sng, group_tempos,
                _release_calls(multiplier, hard_restart_frames), log)
        if pre_note_hr:
            # After release_row: it keys rows by pattern number too, and its
            # KEYOFFs sit on the same rest rows (the note column), this one
            # on the command column (goatwriter.pre_note_hr).
            sng = _pre_note_hr_pass(sng, group_tempos, multiplier,
                                    _find_hr_pair(sid.data), log)
        if drum_pre_onset:
            # Last, on the finished rows and records (goatwriter.drum_pre_onset).
            sng = _drum_pre_onset_pass(sng, sid, det, sustain_exact,
                                       cut_release, effects, log)
        if two_row is not None:
            # Behind `drum_pre_onset`: the program copied is the final one.
            sng = ring_two_row_drums(sng, two_row, log)
        if triangle_swing:
            # After every pass that copies a record's rows into a clone, or
            # keys a row by the instrument it names: this one renames both.
            sng = triangle_swing_pass(sng, sid, det, multiplier, log,
                                      record_depth=swing_record_depth)
        if triangle_loop:
            # After every pass that reads a row's vibrato command or clones a
            # record: it takes both away (goatwriter.tri_loop).
            sng = _triangle_loop_pass(sng, sid, det, multiplier, log)
        if drum_note_fall and effects:
            # The same option on a player with no outer gate. Behind the
            # swing, which reads a record's plain rows where they were laid
            # and packs the wavetable this one then writes into.
            sng = drum_frame_falls(sng, sid, det, multiplier, log)
        if tie_landing:
            # Before the pulse passes, which read what a note starts.
            sng = strike_landings(sng, log)
        if pulse_resync and pulse:
            # Last: it takes command columns nobody else wanted, pattern
            # slots nobody else filled, and renumbers the pulse table.
            sng = _pulse_resync_pass(
                sng, sid, det, multiplier, log,
                **({} if rests is None else {"rests": rests}))
        if dwell_reading is not None and not dwell_declined:
            # Last of the pulse passes, for the same reasons.
            dwelt = dwell_song(
                sng, dwell_reading, multiplier, log,
                reach=PULSE_DWELL_SECONDS if pulse_dwell_long else 0.0,
                cover=pulse_dwell_cover,
                tail=PULSE_DWELL_SECONDS if pulse_dwell_tail else 0.0,
                tail_band=pulse_dwell_tail_band)
            if dwelt is None:
                dwell_declined.append(True)
            sng = dwelt or sng
        if prev_class_firstwave and class_later:
            # The same pass as above, on the plays `pulse_dwell` has written.
            sng = _prev_class_firstwave(
                sng, group_tempos, multiplier, log,
                raw_gate_legato=(_wave_program_has_jump(sid, det)
                                 and _wave_program_set_stores(sid, det)),
                sync_from_chip=bool(getattr(det, "voice_laps", None)))
            sng = _tie_gate_off(sng, group_tempos, multiplier, log)
        if vibrato_phase and getattr(det, "tie_marks", None):
            # Behind the pulse passes, which hold the width over a tie, and
            # ahead of those that renumber the wavetable.
            sng = lay_tie_chains(sng, det.tie_marks, log)
        if vibrato_resync and vibrato:
            # After the pulse pass, whose pointers keep the rows they took;
            # it renumbers the wavetable.
            sng = _vibrato_resync_pass(sng, sid, det, multiplier, log)
        # After every pass that writes or renumbers the wavetable: the
        # gate-off arpeggio's one-call attack held a frame (gateoff_attack).
        if effects and fmt != FORMAT_GTS2:
            sng = _hold_gateoff_attacks(sng, multiplier, log)
        if row_schedule and skip_gate and group_tempos and not step_tempos:
            # On the finished rows, after every pass that writes a command
            # column or clones a pattern; before the gatetimer fit, which
            # reads the shorter rows this writes (goatwriter.row_schedule).
            # The header's number of each emitted group: a subtune dropped
            # in front of one must not shift whose counters it is read by.
            sng = _schedule_rows(sng, multiplier,
                                 find_song_speeds(sid, det), sid, log=log,
                                 done=scheduled_rows, timer=row_schedule_gap,
                                 pre_note=(_find_hr_pair(sid.data)
                                           if pre_note_hr else None),
                                 tie_onset=partial(_tie_onset, sid, det,
                                                   max(1, multiplier)),
                                 numbers=[c["subtune"] for c in subtune_census
                                          if c["fate"] in ("emitted",
                                                           "placeholder")])
        if fmt != FORMAT_GTS2 and group_tempos:
            # Last, on the finished rows and records: a track that shortens
            # its rows mid-song stalls every voice whose gatetimer the new
            # row does not reach (goatwriter.row_gatetimer).
            sng = _fit_row_gatetimers(sng, multiplier, row_ticks, log)
        if vibrato_rows and vibrato and fmt != FORMAT_GTS2:
            # On the finished rows, their lengths and their wavetable: it
            # takes the command columns nobody else wanted and cuts patterns.
            sng = _vibrato_rows_pass(sng, sid, det, multiplier, log)
        if call_pitch and vibrato and effects and fmt != FORMAT_GTS2:
            # On the finished rows too, and after every pass that writes a
            # wavetable program: it takes the rows they left.
            sng = _pitch_by_call(sng, sid, det, multiplier, log)
        if ((gate_swing and vibrato or gate_slide and slides) and effects
                and fmt != FORMAT_GTS2):
            # The same place, for the same reason.
            sng = gate_tick_programs(sng, sid, det, multiplier,
                                     gate_swing and vibrato,
                                     slide_steps if gate_slide else None,
                                     log)
        if lap_plans:
            # Last of all: they take the pattern slots every other pass left.
            first_group = (max(0, getattr(sid, "start_song", 1) - 1)
                           if len(tracks) // 3 == subtunes_before else 0)
            left = lap_plans
            if pulse_phase_lap_recut:
                sng, laid = lay_recut_laps(sng, left, lap_widths,
                                           first_group, MAX_PATTERNS, log)
                left = {t: p for t, p in left.items() if t not in laid}
            if left and pulse_phase_spare_laps:
                sng = lay_spare_laps(sng, left, first_group, lap_window, log)
        if pulse and pulse_plan is None and group_tempos:
            sng = lay_slow_steps(sng, sid, det, multiplier, phase_lead,
                                 max(group_tempos), log)
        if lo_reading is not None:
            # Behind them too: it reads what the orderlists play, all passes.
            sng = lay_lo_run(sng, lo_reading, multiplier, log)
        if pass_bases and not regrid_passes_first:
            # Last: every planner that counts what the orderlists play has
            # seen one pass, and the first pass keeps its bytes.
            sng = _write_passes(sng, log)
        if tie_vibrato_delay and vibrato and not (row_schedule_gap
                                                  and scheduled_rows):
            # Last of all: it reads which empty command first runs a tie's
            # vibrato, and takes only the record numbers every other pass
            # left (the gatetimer fit wants eight on Knucklebusters).
            sng = tie_vibrato_delays(sng, sid, det, max(1, multiplier), log)
        if gate_held_effects and effects and group_tempos:
            # The last: it takes the wavetable rows, the command columns and
            # the pattern numbers every other pass left.
            sng = hold_gated_effects(sng, sid, det, multiplier,
                                     group_tempos, log)
        if vibrato_phase:
            # The last: which bytes the packed player takes for a command
            # depends on every row the table ends up with.
            sng = packed_waves(sng)
        return sng

    dwell_declined: List[bool] = []
    passes_short: List[int] = []
    sng = _assemble(tracks, new_patterns,
                    gate_off_firstwave_instruments, log)
    if passes_short and pitch_tie_phase and phase_split_over_passes:
        # The laps `pitch_seq_lap_tracks` writes out cost pattern copies the
        # re-grid's passes are due, and the passes are the row clock: without
        # the laps (`keep` names every track), from the same copies.
        det.regrid_pass_tracks = set(range(len(pristine[0])))
        log("Pitch phase laps........: dropped, the re-grid's passes did not "
            "fit beside them; built again without")
        sng = _assemble(copy.deepcopy(pristine[0]),
                        copy.deepcopy(pristine[1]),
                        gate_off_firstwave_instruments, lambda message: None)
    if dwell_declined:
        # The notes were left without their phases for it: with them.
        return convert(sid_path, log=log, **dict(opts, pulse_dwell=False))
    if startup_possible and pack_subtune(find_song_speeds(sid, det),
                                         sid.start_song) in scheduled_rows:
        # The startup record chooses a phase for rows of one length. Rows on
        # the player's counters start on its calls already, at the default
        # phase: build as a song that takes no record does.
        position = (_call_phase.default_onset_position(multiplier)
                    if multiplier >= 2 else None)
        opening = (tuple(range(1, GT_TEMPO_INSTRUMENT)) if row_schedule_gap
                   else gate_off_firstwave_instruments)
        if (position != onset_holder[0]
                or opening != gate_off_firstwave_instruments):
            onset_holder[0] = position
            # The vibrato chains start on a note's second row, whose call the
            # schedule has now settled (`vibrato_phase`, `rows_scheduled`).
            det.rows_scheduled = row_schedule_gap
            scheduled_rows.clear()
            again = _assemble(copy.deepcopy(pristine[0]),
                              copy.deepcopy(pristine[1]), opening,
                              lambda message: None)
            if row_schedule_gap and pack_subtune(
                    find_song_speeds(sid, det),
                    sid.start_song) not in scheduled_rows:
                # The longer build left the schedule no room.
                det.rows_scheduled = False
                again = _assemble(copy.deepcopy(pristine[0]),
                                  copy.deepcopy(pristine[1]), opening,
                                  lambda message: None)
            sng = again
        return sng
    # The packed song's call phase (goatwriter.call_phase): part of what
    # `skip_gate` means, because it is the phase of the grid that option
    # corrects the rows to. After the drop above, which would remove the
    # record -- no pattern names it. Only where every note's onset is the
    # call after its tick 0 (`call_phase.ONSET_CALL`): a firstwave that
    # writes a waveform (`no_test_restart`, `real_firstwave_instruments`)
    # puts some onsets on tick 0 itself, and no one phase serves both. Not
    # where an orderlist `$FE nn` changes the tempo mid-song: the grid moves.
    startup = (startup_phase(
                   sid, det, multiplier, group_tempos,
                   lambda subtune, horizon: onset_rows(sng, subtune, horizon))
               if (skip_gate and group_tempos and not step_tempos
                   and not no_test_restart and not real_firstwave_instruments)
               else None)

    def _late_starts(blob: bytes, calls: int) -> bytes:
        # The last pass: which call a row starts on is settled here. Not
        # where the programs were laid out for that call already
        # (`wave_program.PAIR_ENDS_FRAME`).
        if (not set_step_exact or not group_tempos or step_tempos
                or onset_holder[0] == multiplier - 1):
            return blob
        return start_programs_late(blob, sid, det, multiplier, group_tempos,
                                   calls, log)

    if startup is None:
        return _late_starts(sng,
                            _call_phase.default_startup_calls(multiplier))
    if onset_holder[0] is not None:
        # The position was predicted from the file alone and the scored phase
        # disagrees (a JMP-form gate): build again without it.
        onset_holder[0] = None
        sng = _assemble(copy.deepcopy(pristine[0]), copy.deepcopy(pristine[1]),
                        gate_off_firstwave_instruments, lambda message: None)
    # **Under the phase the note-init call is the one frame in m that can be
    # sampled, and it is sampled in the frame BEFORE the original's onset.**
    # `startup_phase` puts our onset (the call after the init) in the
    # original's frame, so an init that is the previous frame's last call is
    # what the trace reads there, and the testbit `$09` it writes selects no
    # waveform: the note before reads one frame short and the gate opens a
    # frame before the original's. The record's own waveform with the gate
    # CLEAR (`goatwriter.gate_off_firstwave`) is what the original's chip
    # holds on that frame, and the next call's wavetable entry writes the
    # gate. Every instrument, because which init calls are sampled is a
    # property of the call grid, not of the instrument
    # (tests/test_gate_off_firstwave_call_phase.py). It is only right WITH
    # the phase -- at the default phase the same byte costs `gate` on the
    # files it does not reach -- so the song is built again with it, from the
    # copies taken before the first build, and kept only where the record is
    # then written. `call_phase.GATE_OFF_FIRSTWAVE` is the seam a test turns
    # off.
    written = None
    if _call_phase.GATE_OFF_FIRSTWAVE:
        phased = _assemble(copy.deepcopy(pristine[0]),
                           copy.deepcopy(pristine[1]),
                           tuple(range(1, GT_TEMPO_INSTRUMENT)),
                           lambda message: None)
        out = add_startup_tempo(phased, startup.tempo, log)
        if len(out) != len(phased):
            written = out
    if dwell_declined:
        return convert(sid_path, log=log, **dict(opts, pulse_dwell=False))
    if written is None:
        out = add_startup_tempo(sng, startup.tempo, log)
        if len(out) != len(sng):
            written = out
    if written is None:
        return _late_starts(sng,
                            _call_phase.default_startup_calls(multiplier))
    log(f"Startup call phase......: instrument 63 AD ${startup.tempo:02X} "
        f"-- a {startup.tempo}-call startup row where gt2reloc's "
        f"default is {startup.default}; onsets off the original's "
        f"frame on {startup.default_mismatched} of {startup.rows} "
        f"rows -> {startup.mismatched}")
    return _late_starts(written, startup.tempo)


def _convert_with_carry_room(sid_path: str, log: Logger, opts: dict):
    """The conversion of a compilation that has skydive windows, with the
    carried-vibrato programs held to the room the held layout leaves, or None
    where the file is not one.

    **The skydive's carried programs are paid for out of tables every further
    player shares.** A window that writes its vibrato out
    (`goatwriter.skydive`) is a pitch-specific program, bigger than the held
    one it replaces; on a compilation the players appended after it land in
    the same 255-row tables, and 5_Title_Tunes' players 2-4 were the first to
    be left out for it (the wavetable needed 269). So the file is converted
    once without them, quietly, to see what is left over, and then for real
    with only that many wave and speed rows to spend on them. Each plan may
    spend all of it, so a second player doing so is caught by the subtune
    count: the conversion with fewer subtunes loses, and the held one is kept
    -- subtune n must stay the original's n.

    Neither pass converts again (`CARRY_VIBRATO` off, `CARRY_BUDGET` set), and
    a player's view is never asked (it is a loaded `SidFile`).
    """
    try:
        sid, det = _detect_tables(load_sid(sid_path), lambda _m: None,
                                  opts.get("engine", 0))
    except (UnsupportedSidError, ConversionAbort, ValueError):
        return None                      # the real pass says why
    if (not det.can_convert or det.skydive is None or len(det.players) < 2
            or isinstance(sid, PlayerView)):
        return None
    held_lines: List[str] = []
    with _gw_skydive.vibrato_carry(False):
        held = convert(sid_path, log=held_lines.append, **opts)
    tables = _parse_song(held).tables
    room = (GT_MAX_TABLELEN - len(tables[0]),
            GT_MAX_TABLELEN - len(tables[3]) if len(tables) > 3 else 0)
    if min(room) > 0:
        log(f"Skydive (bit $02).......: a compilation of {len(det.players)} "
            f"players; carried programs held to {room[0]} wavetable and "
            f"{room[1]} speed-table row(s) beyond the held layout")
        with _gw_skydive.vibrato_carry(True, room):
            carried = convert(sid_path, log=log, **opts)
        if carried[HEADER_LEN] >= held[HEADER_LEN]:
            return carried
        log("Skydive (bit $02).......: the carried programs left players out "
            "of the compilation; the held conversion follows")
    for line in held_lines:
        log(line)
    return held


def _append_players(sng: bytes, sid: SidFile, det: Detection, multiplier: int,
                    opts: dict, log: Logger) -> bytes:
    """`sng` with players 1..N-1 of a compilation appended as subtunes.

    Every gate below is a refusal to guess, and a refusal keeps what came
    before it -- the subtunes appended so far -- because subtune n of the
    result must be the original's subtune n, and skipping a player would
    renumber every one after it:

    * the dispatch names two or more players (`det.players`) and the first is
      the one `detect()` already read, so `sng`'s subtunes ARE player 0's;
    * `sng` carries exactly player 0's subtunes, numbered 0..B-1;
    * player k owns the next subtune number and is entered with A = 0, so a
      one-subtune view reads the orderlist the original plays
      (`detect.player_view`);
    * the view re-detects to player k's own tables (`find_players`' reading);
    * the appended song fits Goattracker's caps (`goatwriter.append_song`).

    Each view converts with this call's options at this file's pack factor,
    except the two that name things in the FIRST player: the per-instrument
    firstwave lists number player 0's instruments, and the unnamed-instrument
    drop runs once, on the finished file, after this.

    **The pulse table is the cap that binds.** 5_Title_Tunes' subtune 0
    spent 214 of its 255 pulse rows on `pulse_phase` in the per-phase
    layout, so players 1-4 appended only without sweeps. On a compilation
    `convert` therefore lays subtune 0's phase table with SHARED RAMPS
    (`build_pulse_phase_table(prefer_short=True)`): 167 rows, the same
    register writes (siddump, 180 s), and players 1-4 then append WITH their
    sweeps, without `pulse_phase` (pulse 248 of 255; measured at 81da71d).
    Their own phase tables still do not fit (player 2's takes 177 rows,
    player 3's 236). The appended players are tried at up to three levels
    -- the file's options, then without `pulse_phase`, then without `pulse`
    (each record's starting width, held) -- and the first level at which
    every player fits is kept; where none does, the one that appends the
    most. Subtune 0 is never degraded: it is the tune the file starts on,
    and nothing appended after it moves its bytes.

    **The instrument cap is the other one**, and none of those levels frees a
    slot: it is checked on the merged file BEFORE `drop_unnamed_instruments`
    runs, so records no pattern names count against 63 until the end
    (5_Title_Tunes: 63 of 63 with 24 dead, 39 once dropped). Where every
    level above left a player out and the option is on, the whole ladder runs
    again with each player's unnamed records dropped before the merge
    (`_append_level(drop_unnamed=True)`). Only then, so a file that appends
    everything keeps its bytes.
    """
    players = det.players
    if isinstance(sid, PlayerView) or len(players) < 2:
        return sng
    first = players[0]
    if first.instr_addr < 0 or first.pattern_lo_addr < 0 \
            or sid.to_offset(first.instr_addr) != det.instr_start \
            or sid.to_offset(first.pattern_lo_addr) != det.pattern_lo:
        log(f"Players.................: {len(players)}, but subtune 0 was not "
            "read from the first; nothing appended")
        return sng
    have = sng[HEADER_LEN]
    if first.subtunes != tuple(range(have)):
        log(f"Players.................: player 0 owns subtunes "
            f"{list(first.subtunes)} and the conversion carries {have}; "
            "nothing appended")
        return sng
    base_opts = dict(opts, real_firstwave_instruments=(),
                     gate_off_firstwave_instruments=(),
                     drop_unnamed_instruments=False, engine=0)
    levels = [("the file's options", base_opts)]
    for flag, what in (("pulse_tie_hold", "without pulse_tie_hold"),
                       ("pulse_phase", "without pulse_phase"),
                       ("pulse", "without pulse sweeps")):
        if levels[-1][1].get(flag):
            levels.append((what, dict(levels[-1][1], **{flag: False})))
    views = {}

    def best_level(drop=False):
        best = None
        for what, level_opts in levels:
            lines: List[str] = []
            out, appended = _append_level(sng, sid, players, have, multiplier,
                                          level_opts, views, lines.append,
                                          drop_unnamed=drop)
            if best is None or appended > best[1]:
                best = (out, appended, what, lines)
            if appended == len(players) - 1:
                break
        return best

    best = best_level()
    if best[1] < len(players) - 1 and _past_table_wave.SPLIT_MIXED:
        # The split of a mixed wave step (past_table_wave) spends wavetable
        # rows and instrument slots every further player shares: where it
        # costs a player its place the steps stay relative, as before.
        with _past_table_wave.mixed_split(False):
            again = best_level()
        if again[1] > best[1]:
            best = (again[0], again[1],
                    again[2] + ", mixed wave steps left relative", again[3])
    if best[1] < len(players) - 1 and opts.get("drop_unnamed_instruments"):
        # The last rung, and the only one that frees instrument slots (and the
        # wave and pulse rows only they reach): a view's own unnamed records
        # are dropped before the merge instead of after it. The finished file
        # drops them anyway (`drop_unnamed_instruments`, which is why this is
        # gated on that option), so nothing audible is given up -- but the
        # cap is checked BEFORE that drop, and a player that fits only
        # once its dead records are gone was refused for them. Tried only
        # after every other level has left a player out, so a file that
        # appends everything today keeps its bytes. 5_Title_Tunes' players
        # carry 63 of 63 slots with 24 of them dead.
        again = best_level(drop=True)
        if again[1] < len(players) - 1 and _past_table_wave.SPLIT_MIXED:
            with _past_table_wave.mixed_split(False):
                relative = best_level(drop=True)
            if relative[1] > again[1]:
                again = (relative[0], relative[1], relative[2]
                         + ", mixed wave steps left relative", relative[3])
        if again[1] > best[1]:
            best = (again[0], again[1],
                    again[2] + ", unnamed instruments dropped from the "
                    "appended players", again[3])
    out, appended, what, lines = best
    for line in lines:
        log(line)
    log(f"Players.................: {appended} of {len(players) - 1} further "
        f"player(s) appended as subtunes {have}..{have + appended - 1} "
        f"({what})" if appended else
        f"Players.................: none of {len(players) - 1} further "
        "player(s) appended")
    return out


def _append_level(sng: bytes, sid: SidFile, players, have: int,
                  multiplier: int, view_opts: dict, views: dict,
                  log: Logger, drop_unnamed: bool = False):
    """(song, players appended) for one set of the appended players' options.

    `drop_unnamed` removes each player's instrument records that none of its
    patterns names (`instrument_drop.drop_unnamed_instruments`) before it is
    merged, which also leaves the table rows only they reached behind."""
    out = sng
    for k in range(1, len(players)):
        p = players[k]
        stop = None
        if k not in views:
            view = None
            if p.subtunes != (have + k - 1,):
                why = f"owns subtunes {list(p.subtunes)}, not [{have + k - 1}]"
            else:
                view = player_view(sid, players, k, multiplier)
                why = None if view is not None else \
                    "is not entered as `LDA #0 / JSR` with one subtune"
            if view is not None:
                _vs, vdet = _detect_tables(view, lambda _m: None)
                if (p.instr_addr < 0 or p.pattern_lo_addr < 0
                        or vdet.instr_start != view.to_offset(p.instr_addr)
                        or vdet.pattern_lo != view.to_offset(p.pattern_lo_addr)):
                    why = "re-detects to tables other than its own"
            views[k] = (view, why)
        view, stop = views[k]
        if stop is None:
            try:
                extra = convert(view, log=lambda m, k=k: log(f"[player {k}] {m}"),
                                **view_opts)
                if drop_unnamed:
                    extra = drop_unnamed_instruments_from(extra)
            except (UnsupportedSidError, ConversionAbort, ValueError) as exc:
                stop = f"does not convert ({exc})"
        if stop is None:
            merged = append_song(out, extra, tag=f"{k}/", log=log)
            if merged is None:
                stop = "does not fit beside the players before it"
            else:
                out = merged
        if stop is not None:
            log(f"*** PLAYER {k} {stop}; subtune {have + k - 1} onward NOT "
                "CONVERTED ***")
            return out, k - 1
    return out, len(players) - 1

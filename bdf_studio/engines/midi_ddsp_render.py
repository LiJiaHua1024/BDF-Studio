"""BDF Studio MIDI-DDSP renderer with explicit scalar expression conditioning overrides.

This module is executed with the isolated MIDI-DDSP environment Python.  Heavy
TensorFlow/MIDI-DDSP imports stay inside the runtime function so its pure
override helper remains testable in the BDF Studio development environment.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Any

# The BDF Studio engine adapter is also named midi_ddsp.py.  Python initially puts
# this script's directory on sys.path, which would shadow the upstream package;
# remove it before importing MIDI-DDSP because the driver needs no BDF Studio module.
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [entry for entry in sys.path if os.path.abspath(entry or os.getcwd()) != _SCRIPT_DIR]


def _env_flag(name: str, legacy_name: str = "") -> str:
    value = os.environ.get(name)
    if value:
        return value
    if legacy_name:
        return os.environ.get(legacy_name, "")
    return ""


FRAME_RATE = 250
SAMPLE_RATE = 16000


EXPRESSION_OVERRIDE_KEYS = ("vibrato", "brightness", "volume", "attack")


def _df_has_column(conditioning_df: Any, col: str, sample_row: Any = None) -> bool:
    columns = getattr(conditioning_df, "columns", None)
    if columns is not None:
        return col in columns
    if sample_row is not None:
        try:
            return col in sample_row
        except TypeError:
            return False
    return False


def _match_note_rows_to_specs(
    conditioning_df: Any,
    note_specs: list[dict[str, Any]],
    frame_rate: int = FRAME_RATE,
) -> list[tuple[Any, Any, dict[str, Any]]]:
    """Match non-rest conditioning rows to override specs by onset/pitch when timestamps exist."""
    rows = [(index, row) for index, row in conditioning_df.iterrows() if int(row["pitch"]) != 0]
    if not rows or not note_specs:
        return []
    has_timestamps = (
        _df_has_column(conditioning_df, "onset", rows[0][1])
        and all(isinstance(spec, dict) and "start_seconds" in spec for spec in note_specs)
    )
    if not has_timestamps:
        return [(index, row, spec) for (index, row), spec in zip(rows, note_specs, strict=False)]
    used_specs: set[int] = set()
    matched: list[tuple[Any, Any, dict[str, Any]]] = []
    for row_index, row in rows:
        raw_onset = float(row["onset"])
        if not math.isfinite(raw_onset):
            raise ValueError(f"conditioning row onset must be finite, got {row['onset']!r}")
        row_onset_s = raw_onset / float(frame_rate)
        row_pitch = int(row["pitch"])
        best_idx = -1
        best_key: tuple[int, float] | None = None
        for spec_idx, spec in enumerate(note_specs):
            if spec_idx in used_specs:
                continue
            spec_start = float(spec["start_seconds"])
            if not math.isfinite(spec_start):
                raise ValueError(f"override spec start_seconds must be finite, got {spec['start_seconds']!r}")
            dt = abs(spec_start - row_onset_s)
            same_pitch = "pitch" in spec and int(spec["pitch"]) == row_pitch
            tol = 0.15 if same_pitch else 0.06
            if dt > tol:
                continue
            rank = (0 if same_pitch else 1, dt)
            if best_key is None or rank < best_key:
                best_key = rank
                best_idx = spec_idx
        if best_idx >= 0:
            used_specs.add(best_idx)
            matched.append((row_index, row, note_specs[best_idx]))
    return matched


def apply_midi_controller_overrides(
    conditioning_df: Any,
    instrument: Any,
    *,
    frame_rate: int = FRAME_RATE,
) -> dict[str, int]:
    """Map MIDI CC1 (mod), CC7/CC11 (volume/expression), and CC74 (brightness) onto conditioning rows."""
    controls = list(getattr(instrument, "control_changes", None) or [])
    if not controls:
        return {"applied": 0}
    rows = [(index, row) for index, row in conditioning_df.iterrows() if int(row["pitch"]) != 0]
    if not rows or not _df_has_column(conditioning_df, "onset", rows[0][1]):
        return {"applied": 0}
    by_cc: dict[int, list[tuple[float, float]]] = {}
    for cc in controls:
        by_cc.setdefault(int(cc.number), []).append((float(cc.time), max(0.0, min(1.0, float(cc.value) / 127.0))))
    for points in by_cc.values():
        points.sort(key=lambda item: item[0])

    def sample_cc(cc_num: int, time_s: float) -> float | None:
        points = by_cc.get(cc_num)
        if not points:
            return None
        value: float | None = None
        for t, v in points:
            if t <= time_s + 1e-6:
                value = v
            else:
                break
        return value

    applied = 0
    for row_index, row in rows:
        t_onset = float(row["onset"]) / float(frame_rate)
        changed = False
        cc1 = sample_cc(1, t_onset)
        if cc1 is not None and _df_has_column(conditioning_df, "vibrato", row):
            conditioning_df.loc[row_index, "vibrato"] = cc1
            changed = True
        cc74 = sample_cc(74, t_onset)
        if cc74 is not None and _df_has_column(conditioning_df, "brightness", row):
            conditioning_df.loc[row_index, "brightness"] = cc74
            changed = True
        cc7 = sample_cc(7, t_onset)
        cc11 = sample_cc(11, t_onset)
        if (cc7 is not None or cc11 is not None) and _df_has_column(conditioning_df, "volume", row):
            vol = (1.0 if cc7 is None else cc7) * (1.0 if cc11 is None else cc11)
            conditioning_df.loc[row_index, "volume"] = max(0.0, min(1.0, vol))
            changed = True
        if changed:
            applied += 1
    return {"applied": applied}


def _extract_rpn0_bend_ranges(instrument: Any, default_range: float) -> list[tuple[float, float]]:
    controls = sorted(list(getattr(instrument, "control_changes", None) or []), key=lambda c: float(c.time))
    msb: int | None = None
    lsb: int | None = None
    coarse: int = int(default_range)
    fine: int = 0
    timeline: list[tuple[float, float]] = []
    for cc in controls:
        num = int(cc.number)
        val = int(cc.value) & 0x7F
        t = float(cc.time)
        if num == 101:
            msb = val
        elif num == 100:
            lsb = val
        elif num == 6 and msb == 0 and lsb == 0:
            coarse = val
            timeline.append((t, max(0.0, float(coarse) + float(fine) / 100.0)))
        elif num == 38 and msb == 0 and lsb == 0:
            fine = val
            timeline.append((t, max(0.0, float(coarse) + float(fine) / 100.0)))
    return timeline


def apply_midi_pitch_bend(q_pitch: Any, instrument: Any, *, frame_rate: int = FRAME_RATE, bend_range_semitones: float | None = None) -> Any:
    """Apply MIDI pitch-bend events onto voiced frames of q_pitch in semitones."""
    import numpy as np

    bends = list(getattr(instrument, "pitch_bends", None) or [])
    if not bends:
        return q_pitch
    output = np.array(q_pitch, copy=True)
    n_frames = output.shape[1]
    if n_frames <= 0:
        return output
    base_range = 2.0 if bend_range_semitones is None else float(bend_range_semitones)
    rpn_ranges = _extract_rpn0_bend_ranges(instrument, base_range) if bend_range_semitones is None else []
    ordered = sorted(bends, key=lambda item: float(item.time))
    times = np.array([float(item.time) for item in ordered], dtype=np.float64)
    ranges_at_bend = []
    for item in ordered:
        bt = float(item.time)
        active_r = base_range
        for rt, rv in rpn_ranges:
            if rt <= bt + 1e-6:
                active_r = rv
            else:
                break
        ranges_at_bend.append(active_r)
    semitones = np.array([float(item.pitch) / 8192.0 * r for item, r in zip(ordered, ranges_at_bend, strict=True)], dtype=np.float64)
    frame_times = np.arange(n_frames, dtype=np.float64) / float(frame_rate)
    bend_curve = np.interp(frame_times, times, semitones, left=0.0, right=float(semitones[-1])).astype(np.float32)
    voiced = output[0, :, 0] > 0.0
    if np.any(voiced):
        output[0, voiced, 0] = np.clip(output[0, voiced, 0] + bend_curve[voiced], 0.0, 127.0)
    return output


def apply_expression_overrides(conditioning_df: Any, note_specs: list[dict[str, Any]], frame_rate: int = FRAME_RATE) -> dict[str, int]:
    """Replace generated per-note scalar expression conditioning matched by onset/pitch."""
    rows = [index for index, row in conditioning_df.iterrows() if int(row["pitch"]) != 0]
    matched = _match_note_rows_to_specs(conditioning_df, note_specs, frame_rate=frame_rate)
    applied = 0
    for row_index, _row, spec in matched:
        changed = False
        for key in EXPRESSION_OVERRIDE_KEYS:
            if key in spec:
                conditioning_df.loc[row_index, key] = max(0.0, min(1.0, float(spec[key])))
                changed = True
        if changed:
            applied += 1
    return {"note_rows": len(rows), "override_specs": len(note_specs), "applied": applied}


def apply_vibrato_overrides(conditioning_df: Any, note_specs: list[dict[str, Any]]) -> dict[str, int]:
    """Backward-compatible wrapper for scalar expression override application."""
    return apply_expression_overrides(conditioning_df, note_specs)


def continuous_pitch_curve(frame_count: int, spec: dict[str, Any], frame_rate: int = FRAME_RATE) -> Any:
    """Return a bounded linear MIDI-pitch contour for one rendered note row.

    The contour is continuous in MIDI pitch space. It is an explicit BDF Studio
    interpretation of ACE's documented glissando/scoop behavior, not a claim
    about ACE's unpublished neural internals.
    """
    import numpy as np

    frame_count = max(0, int(frame_count))
    if not frame_count:
        return np.zeros((0,), dtype=np.float32)
    target = max(0.0, min(127.0, float(spec.get("to_pitch", 0.0))))
    start = max(0.0, min(127.0, float(spec.get("from_pitch", target))))
    if frame_count == 1:
        return np.array([target], dtype=np.float32)
    raw_transition_frames = int(round(float(spec.get("transition_seconds", 0.0)) * frame_rate))
    if raw_transition_frames <= 0:
        return np.full((frame_count,), target, dtype=np.float32)
    transition_frames = max(2, min(frame_count, raw_transition_frames))
    curve = np.full((frame_count,), target, dtype=np.float32)
    curve[:transition_frames] = np.linspace(start, target, transition_frames, dtype=np.float32)
    curve[-1] = target
    return curve


def apply_continuous_pitch_overrides(q_pitch: Any, conditioning_df: Any, note_specs: list[dict[str, Any]], frame_rate: int = FRAME_RATE) -> tuple[Any, dict[str, Any]]:
    """Replace per-frame q_pitch rows for specs carrying continuous pitch contours."""
    import numpy as np

    rows = [(index, row) for index, row in conditioning_df.iterrows() if int(row["pitch"]) != 0]
    matched = _match_note_rows_to_specs(conditioning_df, note_specs, frame_rate=frame_rate)
    output = np.array(q_pitch, copy=True)
    contours = []
    for row_number, (row_index, row, spec) in enumerate(matched):
        contour_spec = spec.get("continuous_pitch")
        if not isinstance(contour_spec, dict):
            continue
        raw_onset = float(row["onset"])
        raw_offset = float(row["offset"])
        if not math.isfinite(raw_onset) or not math.isfinite(raw_offset):
            raise ValueError("continuous pitch override onset/offset must be finite")
        onset_int = int(raw_onset)
        if onset_int < 0 or onset_int >= output.shape[1]:
            raise ValueError(f"continuous pitch override onset {onset_int} out of bounds for {output.shape[1]} frames")
        onset = onset_int
        offset = min(int(raw_offset), output.shape[1] - 1)
        if offset < onset:
            continue
        frame_count = offset - onset + 1
        curve = continuous_pitch_curve(frame_count, contour_spec, frame_rate=frame_rate)
        if len(curve) != frame_count:
            continue
        output[0, onset:offset + 1, 0] = curve
        target = float(contour_spec.get("to_pitch", row["pitch"]))
        contours.append({
            "row": row_number,
            "row_index": int(row_index) if isinstance(row_index, int) else str(row_index),
            "kind": str(contour_spec.get("kind", "continuous")),
            "frames": frame_count,
            "transition_frames": max(2, min(frame_count, int(round(float(contour_spec.get("transition_seconds", 0.0)) * frame_rate)))) if float(contour_spec.get("transition_seconds", 0.0)) > 0 else 0,
            "from_pitch": float(contour_spec.get("from_pitch", target)),
            "to_pitch": target,
            "first_pitch": float(curve[0]),
            "final_pitch": float(curve[-1]),
            "max_abs_deviation": float(np.max(np.abs(curve - target))) if frame_count else 0.0,
        })
    return output, {
        "note_rows": len(rows),
        "override_specs": len(note_specs),
        "applied": len(contours),
        "contours": contours,
    }


def synthesize_with_expression_overrides(
    midi_file: str,
    output_dir: str,
    expression_override_path: str,
    *,
    synthesis_generator_weight_path: str | None = None,
    expression_generator_weight_path: str | None = None,
) -> None:
    """Synthesize one MIDI file after applying BDF Studio scalar expression conditioning."""
    import pickle

    import numpy as np
    import pretty_midi
    import tensorflow as tf
    from midi_ddsp.data_handling.instrument_name_utils import (
        INST_NAME_TO_MIDI_PROGRAM_DICT,
        MIDI_PROGRAM_TO_INST_ID_DICT,
        MIDI_PROGRAM_TO_INST_NAME_DICT,
    )
    from midi_ddsp.midi_ddsp_synthesize import load_pretrained_model
    from midi_ddsp.utils.audio_io import save_wav
    from midi_ddsp.utils.inference_utils import (
        conditioning_df_to_dict,
        conditioning_df_to_midi_features,
        ensure_same_length,
        expression_generator_output_to_conditioning_df,
    )
    from midi_ddsp.utils.midi_synthesis_utils import note_list_to_sequence

    with open(expression_override_path, encoding="utf-8") as handle:
        expression_payload = json.load(handle)
    override_parts = expression_payload.get("parts", []) if isinstance(expression_payload, dict) else []

    synthesis_generator, expression_generator = load_pretrained_model(
        synthesis_generator_path=synthesis_generator_weight_path,
        expression_generator_path=expression_generator_weight_path,
    )

    filename = os.path.splitext(os.path.basename(midi_file))[0]
    piece_output_dir = os.path.join(output_dir, filename)
    os.makedirs(piece_output_dir, exist_ok=True)

    allowed_midi_program = list(INST_NAME_TO_MIDI_PROGRAM_DICT.values())[:-1]
    midi_data = pretty_midi.PrettyMIDI(midi_file)
    instrument_id_all = []
    conditioning_df_all = []
    part_synth_by_model = []
    midi_audio_all = {}
    override_report: dict[str, Any] = {"parts": {}, "continuous_pitch": {}, "warnings": []}
    midi_features_all = []

    for part_number, instrument in enumerate(midi_data.instruments):
        midi_program = instrument.program
        if midi_program not in allowed_midi_program:
            instrument_name = MIDI_PROGRAM_TO_INST_NAME_DICT.get(midi_program, str(midi_program))
            raise RuntimeError(
                f"BDF Studio MIDI-DDSP driver does not support program {midi_program} "
                f"({instrument_name}); export only open-model AI instruments"
            )
        note_sequence = note_list_to_sequence(instrument.notes, fs=FRAME_RATE)
        instrument_id = tf.constant([MIDI_PROGRAM_TO_INST_ID_DICT[midi_program]])
        instrument_id_all.append(instrument_id)
        note_sequence["instrument_id"] = instrument_id
        expression_generator_outputs = expression_generator(note_sequence, out=None, training=False)
        conditioning_df = expression_generator_output_to_conditioning_df(
            expression_generator_outputs["output"], note_sequence
        )
        part_overrides = []
        if part_number < len(override_parts):
            part_overrides = override_parts[part_number].get("notes", [])
        apply_midi_controller_overrides(conditioning_df, instrument, frame_rate=FRAME_RATE)
        stats = apply_expression_overrides(conditioning_df, part_overrides)
        override_report["parts"][str(part_number)] = stats
        if stats["note_rows"] != stats["override_specs"]:
            override_report["warnings"].append(
                f"part {part_number}: {stats['note_rows']} rendered notes but {stats['override_specs']} override specs"
            )
        base_features = conditioning_df_to_midi_features(conditioning_df)
        q_pitch, continuous_stats = apply_continuous_pitch_overrides(base_features[0], conditioning_df, part_overrides)
        q_pitch = apply_midi_pitch_bend(q_pitch, instrument, frame_rate=FRAME_RATE)
        midi_features_all.append((q_pitch, q_pitch, q_pitch, base_features[3], base_features[4]))
        override_report["continuous_pitch"][str(part_number)] = continuous_stats
        conditioning_df_all.append(conditioning_df)
        part_synth_by_model.append(part_number)

    if not conditioning_df_all:
        raise RuntimeError("MIDI contains no synthesizable MIDI-DDSP instrument notes")

    conditioning_dict_all = [conditioning_df_to_dict(conditioning_df) for conditioning_df in conditioning_df_all]
    conditioning_dict = {}
    for key in conditioning_dict_all[0].keys():
        conditioning_dict[key] = tf.concat(ensure_same_length([item[key] for item in conditioning_dict_all]), 0)
    midi_features_concat = []
    for feature_index in range(len(midi_features_all[0])):
        midi_features_concat.append(tf.concat(ensure_same_length([item[feature_index] for item in midi_features_all]), 0))
    midi_features = tuple(midi_features_concat)
    instrument_id_batch = tf.concat(instrument_id_all, 0)
    midi_audio, _midi_control_params, _midi_synth_params = synthesis_generator.gen_audio_from_cond_dict(
        conditioning_dict,
        midi_features,
        instrument_id=instrument_id_batch,
        display_progressbar=False,
    )
    for index in range(midi_audio.shape[0]):
        part_number = part_synth_by_model[index]
        midi_audio_all[part_number] = midi_audio[index].numpy()

    midi_audio_mix = np.sum(
        np.stack(
            ensure_same_length([audio.astype(np.float64) for audio in midi_audio_all.values()], axis=0),
            axis=-1,
        ),
        axis=-1,
    )
    if len(midi_audio_all) > 1:
        midi_audio_mix = midi_audio_mix / math.sqrt(float(len(midi_audio_all)))
    if midi_audio_mix.size and not np.isfinite(midi_audio_mix).all():
        raise RuntimeError("MIDI-DDSP produced non-finite instrument audio")
    mix_peak = float(np.max(np.abs(midi_audio_mix))) if midi_audio_mix.size else 0.0
    if mix_peak > 0.98:
        midi_audio_mix = midi_audio_mix * (0.98 / mix_peak)
    for part_number, instrument in enumerate(midi_data.instruments):
        instrument_name = MIDI_PROGRAM_TO_INST_NAME_DICT[instrument.program]
        save_wav(
            midi_audio_all[part_number],
            os.path.join(piece_output_dir, f"{part_number}_{instrument_name}.wav"),
            SAMPLE_RATE,
        )
    save_wav(midi_audio_mix, os.path.join(piece_output_dir, "mix.wav"), SAMPLE_RATE)
    with open(os.path.join(piece_output_dir, "bdf_studio_expression_report.json"), "w", encoding="utf-8") as handle:
        json.dump(override_report, handle, indent=2, sort_keys=True)
    with open(os.path.join(piece_output_dir, "conditioning_dfs.pickle"), "wb") as handle:
        pickle.dump(conditioning_df_all, handle)
    if _env_flag("BDF_STUDIO_MIDI_DDSP_SAVE_CONTROL_PARAMS") == "1":
        control_params_serializable = [item.numpy() if hasattr(item, "numpy") else item for item in _midi_control_params]
        with open(os.path.join(piece_output_dir, "midi_control_params.pickle"), "wb") as handle:
            pickle.dump(control_params_serializable, handle)


def main() -> None:
    """Parse arguments and run the expression-aware MIDI-DDSP renderer."""
    parser = argparse.ArgumentParser(description="Synthesize MIDI with BDF Studio expression conditioning.")
    parser.add_argument("--midi_path", required=True)
    parser.add_argument("--output_dir", required=True)
    parser.add_argument("--expression_overrides", required=True)
    parser.add_argument("--synthesis_generator_weight_path", default=None)
    parser.add_argument("--expression_generator_weight_path", default=None)
    args = parser.parse_args()
    synthesize_with_expression_overrides(
        args.midi_path,
        args.output_dir,
        args.expression_overrides,
        synthesis_generator_weight_path=args.synthesis_generator_weight_path,
        expression_generator_weight_path=args.expression_generator_weight_path,
    )


if __name__ == "__main__":
    main()

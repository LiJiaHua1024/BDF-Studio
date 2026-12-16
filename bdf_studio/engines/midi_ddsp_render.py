"""OpenACE MIDI-DDSP renderer with explicit scalar expression conditioning overrides.

This module is executed with the isolated MIDI-DDSP environment Python.  Heavy
TensorFlow/MIDI-DDSP imports stay inside the runtime function so its pure
override helper remains testable in the OpenACE development environment.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

# The OpenACE engine adapter is also named midi_ddsp.py.  Python initially puts
# this script's directory on sys.path, which would shadow the upstream package;
# remove it before importing MIDI-DDSP because the driver needs no OpenACE module.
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


def apply_expression_overrides(conditioning_df: Any, note_specs: list[dict[str, Any]]) -> dict[str, int]:
    """Replace generated per-note scalar expression conditioning in row order.

    MIDI-DDSP inserts rest rows between notes, but non-rest rows preserve note
    order inside one monophonic exported lane. OpenACE exports one instrument
    part per lane and emits override notes in that same chronological order.
    Overrides are scalar per note because the upstream synthesis conditioning
    interface is scalar, not continuous automation.
    """
    rows = [index for index, row in conditioning_df.iterrows() if int(row["pitch"]) != 0]
    applied = 0
    for row_index, spec in zip(rows, note_specs, strict=False):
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

    The contour is continuous in MIDI pitch space. It is an explicit OpenACE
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
    output = np.array(q_pitch, copy=True)
    contours = []
    for row_number, ((row_index, row), spec) in enumerate(zip(rows, note_specs, strict=False)):
        contour_spec = spec.get("continuous_pitch")
        if not isinstance(contour_spec, dict):
            continue
        onset = max(0, int(row["onset"]))
        offset = min(int(row["offset"]), output.shape[1] - 1)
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
    """Synthesize one MIDI file after applying OpenACE scalar expression conditioning."""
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
                f"OpenACE MIDI-DDSP driver does not support program {midi_program} "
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
        stats = apply_expression_overrides(conditioning_df, part_overrides)
        override_report["parts"][str(part_number)] = stats
        if stats["note_rows"] != stats["override_specs"]:
            override_report["warnings"].append(
                f"part {part_number}: {stats['note_rows']} rendered notes but {stats['override_specs']} override specs"
            )
        base_features = conditioning_df_to_midi_features(conditioning_df)
        q_pitch, continuous_stats = apply_continuous_pitch_overrides(base_features[0], conditioning_df, part_overrides)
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
    for part_number, instrument in enumerate(midi_data.instruments):
        instrument_name = MIDI_PROGRAM_TO_INST_NAME_DICT[instrument.program]
        save_wav(
            midi_audio_all[part_number],
            os.path.join(piece_output_dir, f"{part_number}_{instrument_name}.wav"),
            SAMPLE_RATE,
        )
    save_wav(midi_audio_mix, os.path.join(piece_output_dir, "mix.wav"), SAMPLE_RATE)
    with open(os.path.join(piece_output_dir, "openace_expression_report.json"), "w", encoding="utf-8") as handle:
        json.dump(override_report, handle, indent=2, sort_keys=True)
    with open(os.path.join(piece_output_dir, "conditioning_dfs.pickle"), "wb") as handle:
        pickle.dump(conditioning_df_all, handle)
    if _env_flag("BDF_STUDIO_MIDI_DDSP_SAVE_CONTROL_PARAMS", "OPENACE_MIDI_DDSP_SAVE_CONTROL_PARAMS") == "1":
        control_params_serializable = [item.numpy() if hasattr(item, "numpy") else item for item in _midi_control_params]
        with open(os.path.join(piece_output_dir, "midi_control_params.pickle"), "wb") as handle:
            pickle.dump(control_params_serializable, handle)


def main() -> None:
    """Parse arguments and run the expression-aware MIDI-DDSP renderer."""
    parser = argparse.ArgumentParser(description="Synthesize MIDI with OpenACE expression conditioning.")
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

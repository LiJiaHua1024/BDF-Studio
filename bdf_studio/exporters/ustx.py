from __future__ import annotations

import hashlib
import math
import os
import shutil
from pathlib import Path

import numpy as np
import yaml

from bdf_studio.core.models import Note, Project, TrackType
from bdf_studio.core.pitch import pitch_envelope_state
from bdf_studio.core.platform_utils import atomic_write_text
from bdf_studio.core.timing import stepped_tempo_events

# OpenUtau's UI palette is name-based, not hex-based. Map BDF Studio's freely colored
# tracks to the closest real OpenUtau color instead of writing an invalid hex string.
_OPENUTAU_COLORS = {
    "Pink": "#F06292",
    "Red": "#EF5350",
    "Orange": "#FF8A65",
    "Yellow": "#FBC02D",
    "Light Green": "#CDDC39",
    "Green": "#66BB6A",
    "Light Blue": "#4FC3F7",
    "Blue": "#4EA6EA",
    "Purple": "#BA68C8",
    "Pink2": "#E91E63",
    "Red2": "#D32F2F",
    "Orange2": "#FF5722",
    "Yellow2": "#FF8F00",
    "Light Green2": "#AFB42B",
    "Green2": "#2E7D32",
    "Light Blue2": "#1976D2",
    "Blue2": "#3949AB",
    "Purple2": "#7B1FA2",
}


def _rgb(color: str) -> tuple[int, int, int] | None:
    value = color.strip().lstrip("#")
    if len(value) != 6:
        return None
    try:
        return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
    except ValueError:
        return None


_OPENUTAU_RGB: tuple[tuple[str, tuple[int, int, int]], ...] = tuple(
    (name, _rgb(hex_val) or (0, 0, 0)) for name, hex_val in _OPENUTAU_COLORS.items()
)


def _nearest_openutau_color(color: str) -> str:
    source = _rgb(color)
    if source is None:
        return "Blue"
    sr, sg, sb = source
    return min(
        _OPENUTAU_RGB,
        key=lambda item: (sr - item[1][0]) ** 2 + (sg - item[1][1]) ** 2 + (sb - item[1][2]) ** 2,
    )[0]


def _track_volume_db(volume: float) -> float:
    """Convert BDF Studio linear track gain to OpenUtau's -24..+12 dB fader scale."""
    vol = float(volume)
    if not math.isfinite(vol):
        raise ValueError("Track volume must be finite")
    if vol <= 0:
        return -24.0
    return round(max(-24.0, min(12.0, 20.0 * math.log10(vol))), 3)


def _track_pan_percent(pan: float) -> float:
    val = float(pan)
    if not math.isfinite(val):
        raise ValueError("Track pan must be finite")
    return round(max(-100.0, min(100.0, val * 100.0)), 3)


def _part_duration(project: Project, max_end_tick: int, tick_scale: float) -> int:
    """Return the minimum beat-aligned UVoicePart duration in OpenUtau's fixed 480 PPQ."""
    last_fixed_tick = max(0, max_end_tick - 1)
    project_tick = max(0, int(math.floor((last_fixed_tick / tick_scale) + 1e-7)))
    bar = project.bar_at_tick(project_tick)
    signature = project.signature_at_bar(bar)
    ticks_per_beat = 480 * 4 / signature.denominator
    bar_start_fixed = project.ticks_for_bar(bar) * tick_scale
    beat = int(math.floor(((last_fixed_tick - bar_start_fixed) / ticks_per_beat) + 1e-7))
    return int(round(bar_start_fixed + ((beat + 1) * ticks_per_beat)))


def _ms_offset_to_ustx_ticks(project: Project, start_ticks: int, offset_ms: float, tick_scale: float) -> int:
    if abs(offset_ms) <= 1e-6:
        return 0
    delta_ticks = project.seconds_to_ticks_from(start_ticks, float(offset_ms) / 1000.0)
    return int(round(delta_ticks * tick_scale))


def _pitch_data(note: Note, previous_note: Note | None = None) -> list[dict[str, float | str]]:
    """Convert cents to OpenUtau pitch units, preserving snap-first and monotonic x."""
    if note.pitch_curve:
        user_data = [
            {"x": round(point.offset_ms, 3), "y": round(point.cents / 10.0, 4), "shape": "io"}
            for point in sorted(note.pitch_curve, key=lambda item: item.offset_ms)
        ]
    else:
        user_data = []
    if note.pitch_snap_first:
        contiguous = previous_note is not None and previous_note.end_ticks == note.start_ticks
        raw_snap_y = (previous_note.pitch - note.pitch) * 10 if contiguous else 0
        snap_y = round(max(-60.0, min(60.0, float(raw_snap_y))), 4)
        first_x = -40
        if user_data and float(user_data[0]["x"]) <= -40:
            first_x = round(float(user_data[0]["x"]) - 1.0, 3)
        automatic_first = {"x": first_x, "y": snap_y, "shape": "io"}
        remaining = [point for point in user_data if float(point["x"]) != float(first_x)] if user_data else []
        data = sorted([automatic_first] + remaining, key=lambda item: float(item["x"]))
    else:
        data = user_data
    if not data:
        data = [{"x": -40, "y": 0, "shape": "io"}]
    if len(data) == 1:
        second_x = 40 if float(data[0]["x"]) < 40 else round(float(data[0]["x"]) + 40.0, 3)
        data.append({"x": second_x, "y": 0, "shape": "io"})
    return data


def _curve(points, mapper, tick_scale: float) -> dict[str, object]:
    ordered = sorted(points, key=lambda point: point.ticks)
    return {
        "abbr": None,
        "xs": [int(round(point.ticks * tick_scale)) for point in ordered],
        "ys": [int(round(mapper(point.value))) for point in ordered],
    }


def _curve_vectorized(points, abbr: str, tick_scale: float) -> dict[str, object]:
    n = len(points)
    ticks_arr = np.fromiter((p.ticks for p in points), dtype=np.float64, count=n)
    vals_arr = np.fromiter((p.value for p in points), dtype=np.float64, count=n)
    if n > 1 and bool(np.any(ticks_arr[1:] < ticks_arr[:-1])):
        order = np.argsort(ticks_arr, kind="mergesort")
        ticks_arr = ticks_arr[order]
        vals_arr = vals_arr[order]

    xs = np.maximum(0, np.rint(ticks_arr * tick_scale).astype(np.int64)).tolist()
    if abbr == "dyn":
        ys = np.rint((np.clip(vals_arr, 0.0, 1.0) - 0.5) * 120.0).astype(np.int64).tolist()
    elif abbr == "pitd":
        ys = np.rint(np.clip(vals_arr, -600.0, 600.0)).astype(np.int64).tolist()
    elif abbr == "voic":
        ys = np.rint(100.0 - np.maximum(0.0, (np.clip(vals_arr, 0.0, 1.0) - 0.5) * 200.0)).astype(np.int64).tolist()
    else:
        ys = np.rint((np.clip(vals_arr, 0.0, 1.0) - 0.5) * 200.0).astype(np.int64).tolist()
    return {"abbr": abbr, "xs": xs, "ys": ys}


def _reference_pitch_at_tick(notes: list[Note], tick: float) -> float | None:
    if not notes:
        return None
    for note in notes:
        if note.start_ticks <= tick <= note.end_ticks:
            return float(note.pitch)
    nearest = min(notes, key=lambda n: min(abs(tick - n.start_ticks), abs(tick - n.end_ticks)))
    return float(nearest.pitch)


def _pitch_curve_ustx(points, notes: list[Note], tick_scale: float) -> dict[str, object]:
    if not any(getattr(p, "absolute_pitch", None) is not None for p in points):
        return _curve_vectorized(points, "pitd", tick_scale)
    ordered = sorted(points, key=lambda p: p.ticks)
    xs = [max(0, int(round(p.ticks * tick_scale))) for p in ordered]
    ys = []
    for p in ordered:
        ref = _reference_pitch_at_tick(notes, float(p.ticks))
        cents, voiced = pitch_envelope_state(ordered, float(p.ticks), ref)
        val = cents if voiced else 0.0
        ys.append(int(round(max(-600.0, min(600.0, val)))))
    return {"abbr": "pitd", "xs": xs, "ys": ys}


def _part_curves(track, tick_scale: float, notes: list[Note] | None = None) -> list[dict[str, object]]:
    curves: list[dict[str, object]] = []
    auto = track.active_vocal_automation(copy_points=False)
    if auto.dynamic:
        curves.append(_curve_vectorized(auto.dynamic, "dyn", tick_scale))
    if auto.pitch_cents:
        resolved_notes = track.active_vocal_notes() if notes is None else notes
        curves.append(_pitch_curve_ustx(auto.pitch_cents, resolved_notes, tick_scale))
    if auto.air:
        curves.append(_curve_vectorized(auto.air, "brec", tick_scale))
    if auto.tension:
        curves.append(_curve_vectorized(auto.tension, "tenc", tick_scale))
    if auto.energy:
        curves.append(_curve_vectorized(auto.energy, "ene", tick_scale))
    if auto.falsetto:
        curves.append(_curve_vectorized(auto.falsetto, "voic", tick_scale))
    if getattr(auto, "gender", None):
        curves.append(_curve_vectorized(auto.gender, "genc", tick_scale))
    return curves


def _wave_part(project: Project, clip, track_index: int, tick_scale: float, output_path: Path) -> dict[str, object]:
    """Map an BDF Studio timeline clip to OpenUtau's source-relative UWavePart semantics."""
    try:
        import soundfile as sf  # type: ignore
    except ImportError as exc:
        raise RuntimeError("USTX wave-part export requires soundfile to measure audio clips") from exc
    source = Path(clip.path).expanduser()
    try:
        info = sf.info(str(source))
    except Exception as exc:
        raise RuntimeError(f"cannot measure USTX wave-part source {source}: {exc}") from exc
    if not getattr(info, "samplerate", 0) or int(info.samplerate) <= 0:
        raise ValueError(f"USTX wave-part source has invalid sample rate: {getattr(info, 'samplerate', None)}")
    file_seconds = info.frames / float(info.samplerate)
    file_start_ticks = clip.start_ticks - clip.offset_ticks
    file_start_seconds = project.ticks_to_seconds(file_start_ticks)
    file_end_ticks = project.seconds_to_ticks_float(file_start_seconds + file_seconds)
    full_source_ticks = int(round(file_end_ticks - file_start_ticks))
    duration_ticks = clip.duration_ticks if clip.duration_ticks is not None else max(1, full_source_ticks - clip.offset_ticks)
    position = int(round(clip.start_ticks * tick_scale))
    skip = int(round(clip.offset_ticks * tick_scale))
    duration = max(1, int(round(duration_ticks * tick_scale)))
    full_duration = max(1, int(round(full_source_ticks * tick_scale)))
    trim = max(0, full_duration - skip - duration)
    source_resolved = source.resolve()
    out_parent = output_path.parent.resolve()
    cross_drive = False
    try:
        rel_candidate = Path(os.path.relpath(source_resolved, out_parent))
    except ValueError:
        rel_candidate = None
        cross_drive = True
    except OSError:
        rel_candidate = None
    if cross_drive:
        relative_path = str(source)
    elif rel_candidate is not None and ".." not in rel_candidate.parts and not rel_candidate.is_absolute():
        relative_path = rel_candidate.as_posix()
    else:
        # Colocate outside audio into a local Audio/ subfolder so exported USTX
        # wave_part relative_path never emits '..' parent traversal rejected on re-import.
        audio_dir = out_parent / "Audio"
        audio_dir.mkdir(parents=True, exist_ok=True)
        dest = audio_dir / source_resolved.name
        if dest.exists() and dest.resolve() != source_resolved:
            try:
                if dest.stat().st_size != source_resolved.stat().st_size:
                    digest = hashlib.sha256(str(source_resolved).encode("utf-8")).hexdigest()[:8]
                    dest = audio_dir / f"{digest}_{source_resolved.name}"
            except OSError:
                digest = hashlib.sha256(str(source_resolved).encode("utf-8")).hexdigest()[:8]
                dest = audio_dir / f"{digest}_{source_resolved.name}"
        if not dest.exists() or dest.resolve() != source_resolved:
            shutil.copy2(source_resolved, dest)
        relative_path = f"Audio/{dest.name}"
    return {
        "name": clip.label or source.name,
        "track_no": track_index,
        "position": position,
        "relative_path": relative_path,
        "file_duration_ms": round(file_seconds * 1000.0, 3),
        "skip": skip,
        "trim": trim,
        "fadein": int(round(clip.fade_in_ticks * tick_scale)),
        "fadeout": int(round(clip.fade_out_ticks * tick_scale)),
    }


def export_ustx(project: Project, output_path: Path) -> Path:
    """Export an OpenUtau 0.10 YAML project using source-derived USTX semantics."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tracks = []
    voice_parts = []
    wave_parts = []
    tick_scale = 480.0 / project.ppq
    default_vibrato = {"length": 0, "period": 175, "depth": 25, "in": 10, "out": 10, "shift": 0, "drift": 0, "vol_link": 0}
    for index, track in enumerate(project.tracks):
        tracks.append(
            {
                "track_name": track.name,
                "track_color": _nearest_openutau_color(track.color),
                "singer": track.openutau_singer or track.diffsinger_voicebank_id,
                "phonemizer": track.openutau_phonemizer or "OpenUtau.Core.DefaultPhonemizer",
                "mute": track.mute,
                "solo": track.solo,
                "volume": _track_volume_db(track.volume),
                "pan": _track_pan_percent(track.pan),
            }
        )
        frozen_clip_id = track.frozen.audio_clip_id if getattr(track, "frozen", None) is not None else None
        for clip in track.clips:
            if clip.disabled or clip.id == frozen_clip_id:
                continue
            wave_parts.append(_wave_part(project, clip, index, tick_scale, output_path))
        if track.type != TrackType.VOCAL:
            continue
        notes = []
        sorted_notes = track.active_vocal_notes()
        max_end = 480
        for note_index, note in enumerate(sorted_notes):
            previous_note = sorted_notes[note_index - 1] if note_index else None
            if note.vibrato:
                freq_hz = float(note.vibrato.frequency_hz)
                if not math.isfinite(freq_hz) or freq_hz <= 0.0:
                    raise ValueError(f"invalid vibrato frequency_hz for USTX export: {note.vibrato.frequency_hz}")
                phase_ratio = (note.vibrato.phase / (2.0 * math.pi)) % 1.0
                vibrato = {
                    "length": round(max(0.0, min(100.0, (1.0 - note.vibrato.start_ratio) * 100.0)), 3),
                    "period": round(max(5.0, min(500.0, 1000.0 / max(0.1, float(note.vibrato.frequency_hz)))), 3),
                    "depth": round(max(5.0, min(200.0, note.vibrato.depth_cents)), 3),
                    "in": round(max(0.0, min(100.0, note.vibrato.attack_ratio * 100.0)), 3),
                    "out": round(max(0.0, min(100.0, note.vibrato.release_ratio * 100.0)), 3),
                    "shift": round(phase_ratio * 100.0, 3),
                    "drift": 0,
                    "vol_link": 0,
                }
            else:
                vibrato = dict(default_vibrato)
            pos = int(round(note.start_ticks * tick_scale))
            dur = max(1, int(round(note.duration_ticks * tick_scale)))
            if pos + dur > max_end:
                max_end = pos + dur
            item = {
                "position": pos,
                "duration": dur,
                "tone": note.pitch,
                "lyric": note.lyric,
                "pitch": {"data": _pitch_data(note, previous_note), "snap_first": note.pitch_snap_first},
                "vibrato": vibrato,
                "tuning": 0,
                "phoneme_expressions": [],
                "phoneme_overrides": [
                    (
                        {"index": i, "phoneme": ph.symbol, "offset": _ms_offset_to_ustx_ticks(project, note.start_ticks, ph.start_ms, tick_scale)}
                        if ph.locked and _ms_offset_to_ustx_ticks(project, note.start_ticks, ph.start_ms, tick_scale) != 0
                        else {"index": i, "phoneme": ph.symbol}
                    )
                    for i, ph in enumerate(note.phonemes)
                    if ph.symbol
                ] if note.phonemes else [],
            }
            notes.append(item)
        voice_parts.append(
            {
                "name": track.name,
                "comment": f"BDF Studio voice_id: {track.voice_id} | lang={track.language} | engine={track.vocal_engine}",
                "track_no": index,
                "position": 0,
                "duration": _part_duration(project, max_end if sorted_notes else 480, tick_scale),
                "notes": notes,
                "curves": _part_curves(track, tick_scale, sorted_notes),
                "masked_curves": [],
            }
        )
    data = {
        "name": project.title,
        "comment": "Exported by BDF Studio",
        "output_dir": "Vocal",
        "cache_dir": "UCache",
        "ustx_version": "0.10",
        "expressions": {},
        "exp_selectors": ["dyn", "pitd", "clr", "eng", "vel", "vol", "atk", "dec", "gen", "bre", "brec", "tenc", "ene", "voic", "genc"],
        "exp_primary": 0,
        "exp_secondary": 1,
        "key": 0,
        "time_signatures": [
            {
                "bar_position": point.bar,
                "beat_per_bar": point.numerator,
                "beat_unit": point.denominator,
            }
            for point in project.normalized_signature_map()
        ],
        "tempos": [
            {"position": int(round(ticks * tick_scale)), "bpm": bpm}
            for ticks, bpm in stepped_tempo_events(project)
        ],
        "tracks": tracks,
        "voice_parts": voice_parts,
        "wave_parts": wave_parts,
    }
    atomic_write_text(
        output_path,
        yaml.dump(data, Dumper=getattr(yaml, "CSafeDumper", yaml.SafeDumper), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return output_path

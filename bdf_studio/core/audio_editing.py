from __future__ import annotations

import copy
import math
import subprocess
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from bdf_studio.core.audio import cleanup_superseded_generated_wav, read_audio
from bdf_studio.core.models import (
    AudioClip,
    Project,
    TimedLyric,
    Track,
    TrackType,
    WarpMarker,
    clear_orphaned_media_render_path,
    new_id,
)
from bdf_studio.core.payload_validation import validate_payload_object_fields
from bdf_studio.core.platform_utils import ffmpeg_install_hint, subprocess_no_window_kwargs

AUDIO_CLIP_OPERATIONS = {"analyze_tempo", "normalize", "reverse", "pitch_shift", "formant_shift", "time_stretch", "align_tempo"}


def _resolve(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else Path.cwd() / path


def _clip_duration(project: Project, clip: AudioClip) -> int:
    return int(clip.duration_ticks or project.ppq * 8)


def _clear_clip_owner_render_path(project: Project, clip: AudioClip, old_path: str) -> None:
    for track in project.tracks:
        if any(item is clip or item.id == clip.id for item in track.clips):
            clear_orphaned_media_render_path(track, [old_path])


def visible_clip_audio(project: Project, clip: AudioClip) -> tuple[np.ndarray, int, float, float]:
    """Return the exact raw visible source segment, zero-padded to its musical clip length."""
    path = _resolve(clip.path)
    if not path.exists():
        raise ValueError(f"audio clip file does not exist: {clip.path}")
    data, sr = read_audio(path)
    if data.ndim == 1:
        data = data[:, None]
    duration_ticks = _clip_duration(project, clip)
    source_offset_seconds = project.seconds_between_ticks(clip.start_ticks - int(clip.offset_ticks or 0), clip.start_ticks)
    visible_seconds = project.tick_duration_seconds(clip.start_ticks, duration_ticks)
    target_len = max(1, int(round(visible_seconds * sr)))
    positions = source_offset_seconds * sr + np.arange(target_len, dtype=np.float64)
    segment = np.zeros((target_len, data.shape[1]), dtype=np.float32)
    sample_index = np.arange(len(data), dtype=np.float64)
    for channel in range(data.shape[1]):
        segment[:, channel] = np.interp(positions, sample_index, data[:, channel], left=0.0, right=0.0)
    return segment, sr, source_offset_seconds, visible_seconds


def coerce_warp_marker_payloads(raw_markers: Iterable[dict[str, Any] | WarpMarker]) -> list[WarpMarker]:
    """Validate one submitted warp-marker array before any expensive rendering occurs."""
    markers: list[WarpMarker] = []
    for raw in raw_markers:
        if isinstance(raw, WarpMarker):
            marker = raw
        else:
            validate_payload_object_fields(raw, WarpMarker, "warp marker")
            for sec_field in ("source_seconds", "target_seconds"):
                if sec_field in raw and isinstance(raw[sec_field], bool):
                    raise ValueError(f"warp marker {sec_field} must be numeric, not boolean")
            marker = WarpMarker.model_validate(raw)
        if marker.source_seconds < 0.0:
            raise ValueError("warp marker source_seconds must be non-negative")
        markers.append(marker)
    seen: set[str] = set()
    for marker in markers:
        if marker.id in seen:
            raise ValueError(f"duplicate warp marker id: {marker.id}")
        seen.add(marker.id)
    return markers


def _write_pcm24(path: Path, data: np.ndarray, sample_rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.asarray(data, dtype=np.float32), sample_rate, subtype="PCM_24")


def _fit_length(data: np.ndarray, expected_len: int) -> np.ndarray:
    if len(data) == expected_len:
        return np.asarray(data, dtype=np.float32)
    if len(data) > expected_len:
        return np.asarray(data[:expected_len], dtype=np.float32)
    padding = np.zeros((expected_len - len(data), data.shape[1]), dtype=np.float32)
    return np.concatenate([np.asarray(data, dtype=np.float32), padding], axis=0)


def _rubberband(segment: np.ndarray, sample_rate: int, *, tempo: float = 1.0, pitch: float = 1.0, transients: str = "crisp") -> np.ndarray:
    """Process audio with ffmpeg's Rubber Band filter while preserving formants for pitch shifts."""
    expected_len = max(1, int(round(len(segment) / tempo)))
    with tempfile.TemporaryDirectory(prefix="bdf-studio-rubberband-") as raw:
        tmp = Path(raw)
        source = tmp / "input.wav"
        output = tmp / "output.wav"
        _write_pcm24(source, segment, sample_rate)
        af = (
            f"rubberband=tempo={tempo:.9f}:pitch={pitch:.9f}:transients={transients}:"
            "formant=preserved:pitchq=quality:channels=together"
        )
        cmd = [
            "ffmpeg", "-hide_banner", "-v", "error", "-y", "-protocol_whitelist", "file,pipe", "-i", str(source),
            "-af", af, "-ar", str(sample_rate), "-c:a", "pcm_s24le", str(output),
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=300, **subprocess_no_window_kwargs())
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
            detail = ""
            if isinstance(exc, subprocess.CalledProcessError):
                detail = exc.stderr.decode("utf-8", "replace")[-500:]
            if isinstance(exc, FileNotFoundError) or "No such filter" in detail or "rubberband" in detail:
                hint = ffmpeg_install_hint("librubberband")
                detail = f"{detail}; {hint}" if detail else hint
            raise ValueError("ffmpeg Rubber Band audio processing failed" + (f": {detail}" if detail else "")) from exc
        processed, sr = read_audio(output)
    if sr != sample_rate:
        raise ValueError("ffmpeg Rubber Band processing returned an unexpected sample rate")
    if processed.ndim == 1:
        processed = processed[:, None]
    return _fit_length(processed, expected_len)



def _warp_visible_seconds(project: Project, clip: AudioClip) -> float:
    """Return the current warped output span in seconds."""
    return project.tick_duration_seconds(clip.start_ticks, _clip_duration(project, clip))


def _warp_input_seconds(project: Project, clip: AudioClip) -> float:
    """Return the unwarped source span consumed by the warp mapping."""
    snapshot = clip.warp_source or {} if clip.warp_active else {}
    if snapshot.get("visible_seconds") is not None:
        return float(snapshot["visible_seconds"])
    duration_ticks = int(snapshot.get("duration_ticks") or _clip_duration(project, clip))
    return project.tick_duration_seconds(clip.start_ticks, duration_ticks)


def default_warp_markers(input_seconds: float, target_seconds: float | None = None) -> list[WarpMarker]:
    output_seconds = input_seconds if target_seconds is None else target_seconds
    return [
        WarpMarker(source_seconds=0.0, target_seconds=0.0),
        WarpMarker(source_seconds=round(float(input_seconds), 6), target_seconds=round(float(output_seconds), 6)),
    ]


def _active_warp_chain(markers: list[WarpMarker], input_seconds: float) -> list[WarpMarker]:
    """Return the renderable marker chain inside the current unwarped crop."""
    ordered = sorted(markers, key=lambda item: item.source_seconds)
    tolerance = 0.0005
    start_index = next((index for index, item in enumerate(ordered) if abs(item.source_seconds) <= tolerance and abs(item.target_seconds) <= tolerance), None)
    end_index = next((index for index, item in enumerate(ordered) if abs(item.source_seconds - input_seconds) <= tolerance), None)
    if start_index is None:
        raise ValueError("the first warp marker must pin source 0s to target 0s")
    if end_index is None or end_index <= start_index:
        raise ValueError("the last warp marker must consume the complete unwarped visible source segment")
    return ordered[start_index:end_index + 1]


def _validate_warp_markers(markers: list[WarpMarker], input_seconds: float) -> list[WarpMarker]:
    if len(markers) < 2:
        raise ValueError("warp requires start and end markers")
    ordered = sorted(markers, key=lambda item: item.source_seconds)
    active = _active_warp_chain(ordered, input_seconds)
    last = active[-1]
    if last.target_seconds < 0.02:
        raise ValueError("the warped clip end must be at least 20ms after the clip start")
    for left, right in zip(active, active[1:], strict=False):
        if right.source_seconds - left.source_seconds < 0.02 or right.target_seconds - left.target_seconds < 0.02:
            raise ValueError("warp markers cannot cross or create segments shorter than 20ms")
    return ordered


def _natural_warp_end_target(markers: list[WarpMarker], input_seconds: float) -> float:
    """Target of the implicit clip end when the tail translates without stretching."""
    tolerance = 0.0005
    constrained = [
        item for item in sorted(markers, key=lambda marker: marker.source_seconds)
        if -tolerance <= float(item.source_seconds) <= float(input_seconds) - tolerance
    ]
    if not constrained:
        return round(float(input_seconds), 6)
    last = constrained[-1]
    return round(float(last.target_seconds) + float(input_seconds) - float(last.source_seconds), 6)


def _warp_end_is_implicit(markers: list[WarpMarker], input_seconds: float, *, include_initial_scaffold: bool = False) -> bool:
    """Whether the stored end scaffold still represents ACE's translating tail.

    BDF Studio persists an end scaffold for crop/boundary editing, but ACE's documented
    behavior is that audio after the last user marker moves with it without
    stretching. While the scaffold equals that natural translation it is implicit:
    interior edits move it. Once the user drags the end away from the natural value
    it becomes an explicit end pin until reset/sync or an exact return to natural.
    """
    ordered = sorted(markers, key=lambda item: item.source_seconds)
    tolerance = 0.0005
    end = next((item for item in reversed(ordered) if abs(float(item.source_seconds) - float(input_seconds)) <= tolerance), None)
    if end is None:
        return False
    constrained_count = sum(1 for item in ordered if -tolerance <= float(item.source_seconds) <= float(input_seconds) - tolerance)
    if constrained_count < 2 and not include_initial_scaffold:
        return False
    return abs(float(end.target_seconds) - _natural_warp_end_target(ordered, input_seconds)) <= 0.0105


def _retarget_implicit_warp_end(markers: list[WarpMarker], previous_markers: list[WarpMarker], input_seconds: float) -> list[WarpMarker]:
    """Move an untouched implicit end scaffold with the last user marker."""
    ordered = sorted((item.model_copy(deep=True) for item in markers), key=lambda item: item.source_seconds)
    tolerance = 0.0005
    end_index = next((index for index in range(len(ordered) - 1, -1, -1) if abs(float(ordered[index].source_seconds) - float(input_seconds)) <= tolerance), None)
    if end_index is None or not _warp_end_is_implicit(previous_markers, input_seconds, include_initial_scaffold=True):
        return ordered
    previous_ordered = sorted(previous_markers, key=lambda item: item.source_seconds)
    previous_end = next((item for item in reversed(previous_ordered) if abs(float(item.source_seconds) - float(input_seconds)) <= tolerance), None)
    if previous_end is None or abs(float(ordered[end_index].target_seconds) - float(previous_end.target_seconds)) > 0.0005:
        return ordered
    ordered[end_index] = ordered[end_index].model_copy(update={"target_seconds": _natural_warp_end_target(ordered, input_seconds)})
    return ordered


def _warp_snapshot(project: Project, clip: AudioClip) -> dict:
    offset_ticks = int(clip.offset_ticks or 0)
    duration_ticks = _clip_duration(project, clip)
    return {
        "path": clip.path,
        "offset_ticks": offset_ticks,
        "duration_ticks": duration_ticks,
        "source_offset_seconds": round(project.seconds_between_ticks(clip.start_ticks - offset_ticks, clip.start_ticks), 6),
        "visible_seconds": round(project.tick_duration_seconds(clip.start_ticks, duration_ticks), 6),
        "fade_in_ticks": int(clip.fade_in_ticks or 0),
        "fade_out_ticks": int(clip.fade_out_ticks or 0),
        "analyzed_bpm": clip.analyzed_bpm,
        "beat_times": list(clip.beat_times or []),
        "downbeat_times": list(clip.downbeat_times or []),
        "transcribed_lyrics": [item.model_dump(mode="json") for item in clip.transcribed_lyrics],
    }


def _unwarped_input(project: Project, clip: AudioClip) -> tuple[np.ndarray, int, float, float, dict]:
    snapshot = dict(clip.warp_source or _warp_snapshot(project, clip))
    path = _resolve(str(snapshot["path"]))
    if not path.exists():
        raise ValueError(f"audio clip file does not exist: {snapshot['path']}")
    data, sample_rate = read_audio(path)
    if data.ndim == 1:
        data = data[:, None]
    offset_ticks = int(snapshot.get("offset_ticks") or 0)
    duration_ticks = int(snapshot.get("duration_ticks") or _clip_duration(project, clip))
    source_offset = float(snapshot.get("source_offset_seconds") if snapshot.get("source_offset_seconds") is not None else project.seconds_between_ticks(clip.start_ticks - offset_ticks, clip.start_ticks))
    visible_seconds = float(snapshot.get("visible_seconds") if snapshot.get("visible_seconds") is not None else project.tick_duration_seconds(clip.start_ticks, duration_ticks))
    snapshot["source_offset_seconds"] = round(source_offset, 6)
    snapshot["visible_seconds"] = round(visible_seconds, 6)
    target_len = max(1, int(round(visible_seconds * sample_rate)))
    positions = source_offset * sample_rate + np.arange(target_len, dtype=np.float64)
    segment = np.zeros((target_len, data.shape[1]), dtype=np.float32)
    sample_index = np.arange(len(data), dtype=np.float64)
    for channel in range(data.shape[1]):
        segment[:, channel] = np.interp(positions, sample_index, data[:, channel], left=0.0, right=0.0)
    slide = float(clip.warp_slide_seconds or 0.0)
    if abs(slide) > 1e-9:
        positions = (source_offset - slide) * sample_rate + np.arange(target_len, dtype=np.float64)
        shifted = np.zeros((target_len, data.shape[1]), dtype=np.float32)
        for channel in range(data.shape[1]):
            shifted[:, channel] = np.interp(positions, sample_index, data[:, channel], left=0.0, right=0.0)
        segment = shifted
        source_offset -= slide
    return segment, sample_rate, source_offset, visible_seconds, snapshot


def _warp_map_time(relative_seconds: float, markers: list[WarpMarker]) -> float:
    value = min(max(0.0, float(relative_seconds)), markers[-1].source_seconds)
    for left, right in zip(markers, markers[1:], strict=False):
        if value <= right.source_seconds + 1e-9:
            span = right.source_seconds - left.source_seconds
            ratio = 0.0 if span <= 0 else (value - left.source_seconds) / span
            return left.target_seconds + ratio * (right.target_seconds - left.target_seconds)
    return markers[-1].target_seconds


def _render_piecewise_warp(segment: np.ndarray, sample_rate: int, markers: list[WarpMarker], transients: str = "crisp") -> np.ndarray:
    piece_records: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
    channels = segment.shape[1]
    half_xfade = max(1, int(round(0.004 * sample_rate)))
    for left, right in zip(markers, markers[1:], strict=False):
        source_len = right.source_seconds - left.source_seconds
        target_len = right.target_seconds - left.target_seconds
        tempo = source_len / target_len
        expected = max(1, int(round(target_len * sample_rate)))

        # Rubber Band has real analysis-edge behavior. Processing each musical
        # segment with surrounding context keeps marker-position transients (often
        # exactly the downbeats being aligned) away from the transform boundary;
        # the context is then trimmed at the same constant time scale.
        pad_seconds = min(0.12, max(0.01, source_len * 0.25))
        left_pad = min(pad_seconds, left.source_seconds)
        right_pad = min(pad_seconds, max(0.0, (len(segment) / sample_rate) - right.source_seconds))
        input_start = int(round((left.source_seconds - left_pad) * sample_rate))
        input_end = min(len(segment), int(round((right.source_seconds + right_pad) * sample_rate)))
        piece = segment[max(0, input_start):max(0, input_end)]
        if len(piece) < max(2, int(0.01 * sample_rate)):
            piece = np.zeros((max(2, int(0.01 * sample_rate)), channels), dtype=np.float32)
        processed = _rubberband(piece, sample_rate, tempo=tempo, transients=transients)
        trim = min(len(processed), int(round((left_pad / tempo) * sample_rate)))
        main = _fit_length(processed[trim:trim + expected], expected)
        pre_tail = processed[max(0, trim - half_xfade):trim]
        post_tail = processed[trim + expected:trim + expected + half_xfade]
        piece_records.append((main, pre_tail, post_tail))
    if not piece_records:
        return np.asarray(segment, dtype=np.float32)
    output = np.concatenate([main for main, _, _ in piece_records], axis=0)
    seam = 0
    for idx in range(len(piece_records) - 1):
        prev_main, _, prev_post = piece_records[idx]
        curr_main, curr_pre, _ = piece_records[idx + 1]
        seam += len(prev_main)
        pre_n = min(half_xfade, len(prev_main) // 2, len(curr_pre))
        post_n = min(half_xfade, len(curr_main) // 2, len(prev_post))
        total = pre_n + post_n
        if total >= 2:
            weights = (0.5 * (1.0 - np.cos(np.pi * np.linspace(0.0, 1.0, total, dtype=np.float32))))[:, None]
            if pre_n > 0:
                w_pre = weights[:pre_n]
                output[seam - pre_n:seam] = prev_main[-pre_n:] * (1.0 - w_pre) + curr_pre[-pre_n:] * w_pre
            if post_n > 0:
                w_post = weights[pre_n:]
                output[seam:seam + post_n] = prev_post[:post_n] * (1.0 - w_post) + curr_main[:post_n] * w_post
    # Per-segment sample rounding may otherwise drift the fixed boundary by a few
    # samples; pin the complete proxy to the exact endpoint target duration.
    return np.asarray(_fit_length(output, max(1, int(round(markers[-1].target_seconds * sample_rate)))), dtype=np.float32)


def _warp_output_crop_offset_ticks(clip: AudioClip) -> int:
    """Return the output-graph crop offset, excluding unwarped media trim before first proxy render."""
    offset = int(clip.offset_ticks or 0)
    snapshot = clip.warp_source or {}
    if clip.warp_active and snapshot and str(clip.path) == str(snapshot.get("path")):
        return offset - int(snapshot.get("offset_ticks") or 0)
    return offset


def warp_graph_origin_ticks(clip: AudioClip) -> int:
    if not clip.warp_active or clip.warp_source is None:
        return int(clip.start_ticks)
    return int(clip.start_ticks) - _warp_output_crop_offset_ticks(clip)


def warp_target_ticks(project: Project, clip: AudioClip, target_seconds: float) -> float:
    origin = warp_graph_origin_ticks(clip)
    absolute_seconds = project.ticks_to_seconds(origin) + float(target_seconds)
    return project.seconds_to_ticks_float(absolute_seconds) - origin


def warp_target_seconds(project: Project, clip: AudioClip, target_ticks: float) -> float:
    origin = warp_graph_origin_ticks(clip)
    return project.ticks_to_seconds(origin + float(target_ticks)) - project.ticks_to_seconds(origin)


def stamp_warp_marker_ticks(project: Project, clip: AudioClip, markers: list[WarpMarker]) -> list[WarpMarker]:
    return [item.model_copy(update={"target_ticks": round(warp_target_ticks(project, clip, item.target_seconds), 6)}) for item in markers]


def _project_snapshot_metadata_through_warp(
    snapshot: dict,
    source_offset: float,
    input_seconds: float,
    active: list[WarpMarker],
) -> tuple[list[TimedLyric], list[float], list[float]]:
    """Project snapshot lyrics and beat/downbeat markers from file seconds into warp output seconds."""
    original_words = [TimedLyric.model_validate(item) for item in snapshot.get("transcribed_lyrics", [])]
    mapped_words: list[TimedLyric] = []
    end_limit = source_offset + input_seconds
    for word in original_words:
        if word.end < source_offset or word.start > end_limit:
            continue
        start_rel = max(source_offset, float(word.start)) - source_offset
        end_rel = min(end_limit, float(word.end)) - source_offset
        mapped_words.append(word.model_copy(update={
            "start": round(_warp_map_time(start_rel, active), 6),
            "end": round(_warp_map_time(end_rel, active), 6),
        }))

    def mapped_times(times: list[float]) -> list[float]:
        values = []
        for source_time in times:
            if source_time < source_offset or source_time > end_limit:
                continue
            values.append(round(_warp_map_time(float(source_time) - source_offset, active), 6))
        return sorted(values)

    return (
        mapped_words,
        mapped_times(list(snapshot.get("beat_times") or [])),
        mapped_times(list(snapshot.get("downbeat_times") or [])),
    )


def update_clip_warp_markers(
    project: Project,
    clip: AudioClip,
    markers: list[WarpMarker],
    uploads_dir: Path,
    previous_markers: list[WarpMarker] | None = None,
    *,
    retarget_implicit_end: bool = True,
    preserve_output_crop: bool = True,
    materialize_slide_pin: bool = True,
) -> tuple[AudioClip, Path]:
    """Render a non-destructive piecewise warp proxy from editable markers.

    Marker source positions are relative to the unwarped input span; target positions
    are relative to the clip start on the rendered output timeline. The end marker may
    therefore change the clip boundary truthfully. The original unwarped reference is
    snapshotted and retained; playback/export use the rendered proxy, so no
    unwarped-but-marked metadata is faked.
    """
    if clip.warp_mode not in {"crisp", "mixed", "smooth"}:
        raise ValueError("warp mode must be crisp, mixed, or smooth")
    segment, sample_rate, source_offset, input_seconds, snapshot = _unwarped_input(project, clip)
    preserved_output_crop = None
    if preserve_output_crop and clip.warp_active and clip.warp_source is not None:
        try:
            previous_active = _active_warp_chain(_validate_warp_markers(previous_markers or clip.warp_markers, input_seconds), input_seconds)
            previous_output_end = float(previous_active[-1].target_seconds)
        except ValueError:
            previous_output_end = project.tick_duration_seconds(clip.start_ticks, _clip_duration(project, clip))
        crop_offset_ticks = _warp_output_crop_offset_ticks(clip)
        crop_start_seconds = project.seconds_between_ticks(clip.start_ticks - crop_offset_ticks, clip.start_ticks)
        crop_duration_seconds = project.tick_duration_seconds(clip.start_ticks, _clip_duration(project, clip))
        crop_end_seconds = crop_start_seconds + crop_duration_seconds
        preserved_output_crop = {
            "start": crop_start_seconds,
            "end": crop_end_seconds,
            "offset_ticks": crop_offset_ticks,
            "follows_end": abs(crop_end_seconds - previous_output_end) <= 0.002,
        }
    slide = float(clip.warp_slide_seconds or 0.0)
    previous_basis = list(previous_markers or clip.warp_markers or [])
    if retarget_implicit_end and abs(slide) <= 1e-9 and previous_basis:
        markers = _retarget_implicit_warp_end(list(markers), previous_basis, input_seconds)
    if materialize_slide_pin and abs(slide) > 1e-9:
        ordered_input = sorted(markers, key=lambda item: item.source_seconds)
        endpoint_identity = (
            len(ordered_input) >= 2
            and abs(ordered_input[0].source_seconds) <= 0.0005
            and abs(ordered_input[-1].source_seconds - input_seconds) <= 0.0005
        )
        adds_constraint = len(ordered_input) > 2 or abs(ordered_input[-1].target_seconds - input_seconds) > 0.0005
        has_slide_pin = any(abs(item.source_seconds - slide) <= 0.0005 for item in ordered_input)
        if endpoint_identity and adds_constraint and not has_slide_pin:
            ordered_input.append(WarpMarker(source_seconds=round(slide, 6), target_seconds=round(slide, 6)))
            markers = sorted(ordered_input, key=lambda item: item.source_seconds)
    ordered = _validate_warp_markers(markers, input_seconds)
    active = _active_warp_chain(ordered, input_seconds)
    output_seconds = active[-1].target_seconds
    if not np.max(np.abs(segment)) > 1e-7:
        raise ValueError("cannot warp a silent or empty visible clip segment")
    output_audio = _render_piecewise_warp(segment, sample_rate, active, clip.warp_mode)
    output = uploads_dir / f"{new_id('clipproc')}_warp.wav"
    _write_pcm24(output, output_audio, sample_rate)
    clip_state = _snapshot_warp_clip_state(clip)
    owner_render_snapshots = [
        (track, track.render_path)
        for track in project.tracks
        if any(item is clip or item.id == clip.id for item in track.clips)
    ]

    try:
        if clip.warp_source is None:
            clip.warp_source = snapshot
        history = list(clip.processing_history or [])
        history.append({
            "operation": "warp",
            "source_path": str(_resolve(str(snapshot["path"]))),
            "source_offset_seconds": round(source_offset, 6),
            "visible_seconds": round(input_seconds, 6),
            "markers": [item.model_dump(mode="json") for item in ordered],
            "mode": "piecewise-rubberband",
            "transients": clip.warp_mode,
        })
        clip.processing_history = history
        previous_clip_path = clip.path
        clip.path = str(output)
        _clear_clip_owner_render_path(project, clip, previous_clip_path)
        if preserved_output_crop is not None:
            crop_start = max(0.0, min(float(preserved_output_crop["start"]), max(0.0, output_seconds - 0.02)))
            desired_end = output_seconds if preserved_output_crop["follows_end"] else min(float(preserved_output_crop["end"]), output_seconds)
            crop_end = max(crop_start + 0.02, desired_end)
            # The first proxy render must drop any unwarped media-trim component from
            # offset_ticks: proxy offsets are purely output-graph crop offsets thereafter.
            clip.offset_ticks = int(preserved_output_crop["offset_ticks"])
            clip.duration_ticks = project.seconds_to_ticks_from(clip.start_ticks, crop_end - crop_start)
        else:
            clip.offset_ticks = 0
            clip.duration_ticks = project.seconds_to_ticks_from(clip.start_ticks, output_seconds)
        ordered = stamp_warp_marker_ticks(project, clip, ordered)
        clip.warp_markers = ordered
        clip.warp_active = True

        clip.transcribed_lyrics, clip.beat_times, clip.downbeat_times = _project_snapshot_metadata_through_warp(
            snapshot, source_offset, input_seconds, active
        )
    except BaseException:
        _restore_warp_clip_state(clip, clip_state)
        for owner_track, prev_render_path in owner_render_snapshots:
            owner_track.render_path = prev_render_path
        try:
            output.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    if previous_clip_path and str(previous_clip_path) != str(output):
        cleanup_superseded_generated_wav(project, previous_clip_path, managed_dir=uploads_dir)
    return clip, output



def _unwarped_timing_reference(project: Project, clip: AudioClip) -> tuple[dict, float, float]:
    snapshot = dict(clip.warp_source or _warp_snapshot(project, clip))
    offset_ticks = int(snapshot.get("offset_ticks") or 0)
    duration_ticks = int(snapshot.get("duration_ticks") or _clip_duration(project, clip))
    source_offset = float(
        snapshot["source_offset_seconds"]
        if snapshot.get("source_offset_seconds") is not None
        else project.seconds_between_ticks(clip.start_ticks - offset_ticks, clip.start_ticks)
    )
    visible_seconds = float(
        snapshot["visible_seconds"]
        if snapshot.get("visible_seconds") is not None
        else project.tick_duration_seconds(clip.start_ticks, duration_ticks)
    )
    return snapshot, source_offset, visible_seconds


def _inverse_warp_map_time(target_seconds: float, markers: list[WarpMarker]) -> float:
    value = min(max(0.0, float(target_seconds)), markers[-1].target_seconds)
    for left, right in zip(markers, markers[1:], strict=False):
        if value <= right.target_seconds + 1e-9:
            span = right.target_seconds - left.target_seconds
            ratio = 0.0 if span <= 0 else (value - left.target_seconds) / span
            return left.source_seconds + ratio * (right.source_seconds - left.source_seconds)
    return markers[-1].source_seconds


def _snapshot_warp_clip_state(clip: AudioClip) -> dict[str, Any]:
    return {
        "path": clip.path,
        "offset_ticks": clip.offset_ticks,
        "duration_ticks": clip.duration_ticks,
        "fade_in_ticks": clip.fade_in_ticks,
        "fade_out_ticks": clip.fade_out_ticks,
        "warp_active": clip.warp_active,
        "warp_mode": clip.warp_mode,
        "warp_slide_seconds": clip.warp_slide_seconds,
        "warp_slide_ticks": clip.warp_slide_ticks,
        "warp_source": copy.deepcopy(clip.warp_source),
        "warp_markers": copy.deepcopy(clip.warp_markers),
        "processing_history": copy.deepcopy(clip.processing_history),
        "transcribed_lyrics": copy.deepcopy(clip.transcribed_lyrics),
        "beat_times": list(clip.beat_times or []),
        "downbeat_times": list(clip.downbeat_times or []),
    }


def _restore_warp_clip_state(clip: AudioClip, state: dict[str, Any]) -> None:
    for field_name, field_value in state.items():
        setattr(clip, field_name, field_value)


def slide_clip_warp(project: Project, clip: AudioClip, slide_seconds: float, uploads_dir: Path) -> tuple[AudioClip, Path]:
    """Slide the complete unwarped source inside fixed clip bounds without stretching."""
    if not clip.warp_active:
        raise ValueError("enable warp before sliding audio")
    _, _, _, input_seconds, _ = _unwarped_input(project, clip)
    active = _active_warp_chain(_validate_warp_markers(clip.warp_markers, input_seconds), input_seconds)
    if len(active) != 2:
        raise ValueError("single-marker slide is only available before additional warp constraints are added")
    slide_raw = float(slide_seconds)
    if not math.isfinite(slide_raw):
        raise ValueError("slide_seconds must be finite")
    slide = max(-input_seconds * 0.95, min(input_seconds * 0.95, slide_raw))
    rollback = _snapshot_warp_clip_state(clip)
    try:
        clip.warp_slide_seconds = round(slide, 6)
        clip.warp_slide_ticks = round(warp_target_ticks(project, clip, slide), 6) if abs(slide) > 1e-9 else None
        history = list(clip.processing_history or [])
        history.append({"operation": "warp_slide", "slide_seconds": clip.warp_slide_seconds})
        clip.processing_history = history
        return update_clip_warp_markers(project, clip, clip.warp_markers, uploads_dir, materialize_slide_pin=False)
    except Exception:
        _restore_warp_clip_state(clip, rollback)
        raise


def set_clip_start_at_warp_position(project: Project, clip: AudioClip, target_seconds: float, uploads_dir: Path) -> tuple[AudioClip, Path]:
    """Make an output-timeline position the cropped unwarped clip start and re-render warp.

    This follows ACE's warp-domain contract: the arrangement start stays fixed, audio
    before the chosen source position no longer plays, a marker is placed at the new
    start, and pre-existing markers are preserved even when rebased outside the crop.
    """
    if not clip.warp_active:
        raise ValueError("enable warp before using Set as clip start")
    segment, sample_rate, source_offset, input_seconds, snapshot = _unwarped_input(project, clip)
    del segment, sample_rate
    ordered = _validate_warp_markers(clip.warp_markers, input_seconds)
    active = _active_warp_chain(ordered, input_seconds)
    output_seconds = active[-1].target_seconds
    target = float(target_seconds)
    if not 0.02 < target < output_seconds - 0.02:
        raise ValueError("Set as clip start requires a position inside the warped clip boundaries")
    cut_source = _inverse_warp_map_time(target, active)
    if not 0.001 < cut_source < input_seconds - 0.001:
        raise ValueError("Set as clip start must leave audible unwarped source audio")
    cut_target = _warp_map_time(cut_source, active)
    new_input = input_seconds - cut_source
    if new_input < 0.02:
        raise ValueError("Set as clip start must leave at least 20ms of source audio")

    graph_origin_ticks = warp_graph_origin_ticks(clip)
    crop_start_seconds = project.seconds_between_ticks(graph_origin_ticks, clip.start_ticks)
    crop_duration_seconds = project.tick_duration_seconds(clip.start_ticks, _clip_duration(project, clip))
    crop_end_seconds = crop_start_seconds + crop_duration_seconds
    follows_end = abs(crop_end_seconds - output_seconds) <= 0.002

    rebased: list[WarpMarker] = []
    for item in ordered:
        rebased.append(item.model_copy(update={
            "source_seconds": round(float(item.source_seconds) - cut_source, 6),
            "target_seconds": round(float(item.target_seconds) - cut_target, 6),
        }))
    start_existing = next((item for item in rebased if abs(item.source_seconds) < 0.0005 and abs(item.target_seconds) < 0.0005), None)
    if start_existing is not None:
        start_existing.source_seconds = 0.0
        start_existing.target_seconds = 0.0
    else:
        rebased.append(WarpMarker(source_seconds=0.0, target_seconds=0.0))
    rebased.sort(key=lambda item: item.source_seconds)

    rollback = _snapshot_warp_clip_state(clip)
    try:
        if clip.warp_source is None:
            clip.warp_source = snapshot
        source_snapshot = dict(clip.warp_source)
        old_offset_ticks = int(source_snapshot.get("offset_ticks") or 0)
        source_origin_ticks = graph_origin_ticks - old_offset_ticks
        # _unwarped_input already subtracted warp_slide_seconds from source_offset.
        new_source_offset = source_offset + cut_source
        new_offset_ticks = int(round(project.seconds_to_ticks_from(source_origin_ticks, new_source_offset)))
        new_duration_ticks = int(round(project.seconds_to_ticks_from(clip.start_ticks, new_input)))
        source_snapshot["offset_ticks"] = max(0, new_offset_ticks)
        source_snapshot["duration_ticks"] = max(1, new_duration_ticks)
        source_snapshot["source_offset_seconds"] = round(new_source_offset, 6)
        source_snapshot["visible_seconds"] = round(new_input, 6)
        clip.warp_source = source_snapshot
        clip.warp_slide_seconds = 0.0
        clip.warp_slide_ticks = None
        history = list(clip.processing_history or [])
        history.append({
            "operation": "set_clip_start",
            "target_seconds": round(target, 6),
            "cut_source_seconds": round(cut_source, 6),
            "cut_target_seconds": round(cut_target, 6),
            "preserved_marker_count": len(rebased),
        })
        clip.processing_history = history
        updated, output = update_clip_warp_markers(
            project,
            clip,
            rebased,
            uploads_dir,
            retarget_implicit_end=False,
            preserve_output_crop=False,
        )
    except Exception:
        _restore_warp_clip_state(clip, rollback)
        raise
    if not follows_end and crop_end_seconds - cut_target >= 0.02:
        new_output_seconds = output_seconds - cut_target
        remaining_output = min(new_output_seconds, crop_end_seconds - cut_target)
        updated.duration_ticks = max(1, project.seconds_to_ticks_from(updated.start_ticks, remaining_output))
    return updated, output


def project_sync_warp_markers(project: Project, clip: AudioClip) -> list[WarpMarker]:
    """Build markers aligning analyzed downbeats to project bar lines."""
    snapshot, source_offset, input_seconds = _unwarped_timing_reference(project, clip)
    downbeats = list(snapshot.get("downbeat_times") or [])
    if not downbeats:
        raise ValueError("sync to project requires analyzed downbeats; run Analyze BPM first")
    clip_start_seconds = project.ticks_to_seconds(warp_graph_origin_ticks(clip))
    clip_end_ticks = int(clip.start_ticks) + int(clip.duration_ticks or project.ppq * 8)
    output_seconds = max(0.05, project.ticks_to_seconds(clip_end_ticks) - clip_start_seconds)
    interior: list[WarpMarker] = []
    edge = 0.021
    for downbeat in sorted(float(item) for item in downbeats):
        source_relative = downbeat - source_offset
        if source_relative <= edge or source_relative >= input_seconds - edge:
            continue
        nominal_seconds = clip_start_seconds + source_relative
        nominal_ticks = project.seconds_to_ticks_float(nominal_seconds)
        nominal_bar = project.bar_at_tick(nominal_ticks)
        candidates = [project.ticks_for_bar(max(0, nominal_bar + offset)) for offset in (-1, 0, 1)]
        nearest_bar_tick = min(candidates, key=lambda candidate: abs(candidate - nominal_ticks))
        target_relative = project.ticks_to_seconds(nearest_bar_tick) - clip_start_seconds
        if target_relative <= edge or target_relative >= output_seconds - edge:
            continue
        if interior and (source_relative - interior[-1].source_seconds < 0.02 or target_relative - interior[-1].target_seconds < 0.02):
            continue
        interior.append(WarpMarker(source_seconds=round(source_relative, 6), target_seconds=round(target_relative, 6)))
    if not interior:
        raise ValueError("no analyzed downbeat can map inside the visible clip boundaries")
    markers = default_warp_markers(input_seconds, output_seconds)
    markers[1:1] = interior
    # Sync creates markers only on detected downbeats. The clip-end scaffold is
    # therefore implicit and must translate the tail at natural speed rather than
    # pinning the tail to the old visible boundary.
    markers[-1] = markers[-1].model_copy(update={"target_seconds": _natural_warp_end_target(markers, input_seconds)})
    return _validate_warp_markers(markers, input_seconds)


def sync_clip_warp_to_project(project: Project, clip: AudioClip, uploads_dir: Path) -> tuple[AudioClip, Path]:
    """Overwrite markers with project-bar-aligned downbeats and render the truthful warp proxy."""
    rollback = _snapshot_warp_clip_state(clip)
    try:
        clip.warp_slide_seconds = 0.0
        clip.warp_slide_ticks = None
        markers = project_sync_warp_markers(project, clip)
        return update_clip_warp_markers(project, clip, markers, uploads_dir)
    except Exception:
        _restore_warp_clip_state(clip, rollback)
        raise

def set_clip_warp_enabled(project: Project, clip: AudioClip, enabled: bool, uploads_dir: Path) -> tuple[AudioClip, Path | None]:
    visible_seconds = _warp_visible_seconds(project, clip)
    if enabled:
        rollback = _snapshot_warp_clip_state(clip)
        try:
            if not clip.warp_markers:
                clip.warp_markers = default_warp_markers(visible_seconds)
            else:
                # Hidden preserved markers remain musical references while warp is off.
                # Reinterpret their durable ticks in the current tempo before rendering.
                clip.warp_markers = [
                    item.model_copy(update={"target_seconds": round(warp_target_seconds(project, clip, item.target_ticks), 6)})
                    if item.target_ticks is not None else item
                    for item in clip.warp_markers
                ]
            if clip.warp_slide_ticks is not None and abs(float(clip.warp_slide_ticks)) > 1e-9:
                clip.warp_slide_seconds = round(warp_target_seconds(project, clip, float(clip.warp_slide_ticks)), 6)
            if clip.warp_source is None:
                # Even an identity warp needs the pre-warp reference pinned immediately:
                # trim flags operate on the independent output crop while warp is on and
                # must not be mistaken for a change to the unwarped input domain.
                clip.warp_source = _warp_snapshot(project, clip)
            if clip.warp_source is not None:
                snapshot = clip.warp_source
                if int(snapshot.get("offset_ticks") or 0) != int(clip.offset_ticks or 0) or int(snapshot.get("duration_ticks") or 0) != _clip_duration(project, clip):
                    raise ValueError("the visible clip trim changed while warp was off; reset warp markers before re-enabling")
            has_slide = abs(float(clip.warp_slide_seconds or 0.0)) > 1e-9
            identity = not has_slide and all(abs(item.source_seconds - item.target_seconds) < 0.0005 for item in clip.warp_markers)
            snapshot = clip.warp_source or {}
            reference_unchanged = (
                str(clip.path) == str(snapshot.get("path"))
                and int(snapshot.get("offset_ticks") or 0) == int(clip.offset_ticks or 0)
                and int(snapshot.get("duration_ticks") or 0) == _clip_duration(project, clip)
            )
            if identity and reference_unchanged:
                source_offset = float(
                    snapshot.get("source_offset_seconds")
                    if snapshot.get("source_offset_seconds") is not None
                    else project.seconds_between_ticks(clip.start_ticks - int(snapshot.get("offset_ticks") or 0), clip.start_ticks)
                )
                input_seconds = float(
                    snapshot.get("visible_seconds")
                    if snapshot.get("visible_seconds") is not None
                    else _warp_visible_seconds(project, clip)
                )
                ordered = _validate_warp_markers(clip.warp_markers, input_seconds)
                active = _active_warp_chain(ordered, input_seconds)
                clip.warp_markers = stamp_warp_marker_ticks(project, clip, ordered)
                clip.transcribed_lyrics, clip.beat_times, clip.downbeat_times = _project_snapshot_metadata_through_warp(
                    snapshot, source_offset, input_seconds, active
                )
                clip.warp_active = True
                return clip, None
            return update_clip_warp_markers(project, clip, clip.warp_markers, uploads_dir, materialize_slide_pin=False)
        except Exception:
            _restore_warp_clip_state(clip, rollback)
            raise

    if clip.warp_active and clip.warp_source:
        snapshot = clip.warp_source
        previous_clip_path = clip.path
        clip.path = str(snapshot["path"])
        _clear_clip_owner_render_path(project, clip, previous_clip_path)
        clip.offset_ticks = int(snapshot.get("offset_ticks") or 0)
        clip.duration_ticks = int(snapshot.get("duration_ticks") or _clip_duration(project, clip))
        clip.fade_in_ticks = int(snapshot.get("fade_in_ticks") or 0)
        clip.fade_out_ticks = int(snapshot.get("fade_out_ticks") or 0)
        clip.analyzed_bpm = snapshot.get("analyzed_bpm")
        clip.beat_times = list(snapshot.get("beat_times") or [])
        clip.downbeat_times = list(snapshot.get("downbeat_times") or [])
        clip.transcribed_lyrics = [TimedLyric.model_validate(item) for item in snapshot.get("transcribed_lyrics", [])]
        history = list(clip.processing_history or [])
        history.append({"operation": "warp_off", "restored_source_path": str(_resolve(clip.path))})
        clip.processing_history = history
        if previous_clip_path and str(previous_clip_path) != str(clip.path):
            cleanup_superseded_generated_wav(project, previous_clip_path, managed_dir=uploads_dir)
    clip.warp_active = False
    return clip, None


def set_clip_warp_mode(project: Project, clip: AudioClip, mode: str, uploads_dir: Path) -> tuple[AudioClip, Path | None]:
    """Select truthful Rubber Band transient handling and re-render active warp."""
    normalized = str(mode or "").strip().lower()
    if normalized not in {"crisp", "mixed", "smooth"}:
        raise ValueError("warp mode must be crisp, mixed, or smooth")
    snapshot = _snapshot_warp_clip_state(clip)
    clip.warp_mode = normalized
    if clip.warp_active and clip.warp_markers:
        try:
            return update_clip_warp_markers(project, clip, clip.warp_markers, uploads_dir, materialize_slide_pin=False)
        except Exception:
            _restore_warp_clip_state(clip, snapshot)
            raise
    return clip, None


def reset_clip_warp_markers(project: Project, clip: AudioClip, uploads_dir: Path) -> tuple[AudioClip, Path | None]:
    snapshot = _snapshot_warp_clip_state(clip)
    previous_markers = [item.model_copy(deep=True) for item in clip.warp_markers]
    markers = default_warp_markers(_warp_input_seconds(project, clip))
    clip.warp_markers = markers
    clip.warp_slide_seconds = 0.0
    clip.warp_slide_ticks = None
    if clip.warp_active:
        try:
            return update_clip_warp_markers(project, clip, markers, uploads_dir, previous_markers=previous_markers)
        except Exception:
            _restore_warp_clip_state(clip, snapshot)
            raise
    # While warp is off the visible original clip may have been trimmed/moved.
    # Resetting is the explicit recovery action: forget the stale pre-warp snapshot
    # so the next enable cleanly rebases onto the current unwarped reference.
    clip.warp_source = None
    return clip, None

def analyze_clip_tempo(project: Project, clip: AudioClip) -> float:
    """Estimate a constant BPM from the exact visible clip segment using local onset analysis."""
    segment, sample_rate, source_offset, _visible = visible_clip_audio(project, clip)
    mono = np.mean(segment, axis=1) if segment.ndim == 2 else segment
    if len(mono) < sample_rate:
        raise ValueError("at least one second of visible audio is required for tempo analysis")
    try:
        import librosa
    except ImportError as exc:
        raise ValueError("librosa is required for local clip tempo analysis") from exc
    onset = librosa.onset.onset_strength(y=np.asarray(mono, dtype=np.float32), sr=sample_rate)
    if not len(onset) or float(np.max(onset)) < 0.05 or float(np.std(onset)) < 0.01:
        raise ValueError("no detectable rhythmic onsets in the visible clip segment")
    tempo, beat_frames = librosa.beat.beat_track(onset_envelope=onset, sr=sample_rate)
    value = float(np.asarray(tempo).reshape(-1)[0])
    if not math.isfinite(value) or not 30.0 <= value <= 300.0:
        raise ValueError("tempo analysis did not produce a plausible BPM estimate")
    beat_times = [round(float(t) + source_offset, 6) for t in librosa.frames_to_time(beat_frames, sr=sample_rate)]
    # Estimate the most accented beat phase in the project meter. This is signal
    # evidence, not a fabricated assumption: the phase with the greatest mean onset
    # strength is treated as the downbeat phase.
    numerator = max(1, int(project.signature_at_tick(clip.start_ticks).numerator))
    if len(beat_frames):
        scores = []
        for phase in range(numerator):
            positions = list(range(phase, len(beat_frames), numerator))
            scores.append(float(np.mean(onset[beat_frames[positions]])) if positions else -1.0)
        best_phase = max(range(numerator), key=lambda phase: scores[phase])
        downbeats = [beat_times[index] for index in range(best_phase, len(beat_times), numerator)]
    else:
        downbeats = []
    if clip.warp_active and clip.warp_source is not None:
        snapshot = dict(clip.warp_source)
        if str(clip.path) == str(snapshot.get("path")):
            snapshot_offset = float(
                snapshot.get("source_offset_seconds")
                if snapshot.get("source_offset_seconds") is not None
                else project.seconds_between_ticks(clip.start_ticks - int(snapshot.get("offset_ticks") or 0), clip.start_ticks)
            )
            snapshot["beat_times"] = list(beat_times)
            snapshot["downbeat_times"] = list(downbeats)
            beat_times = [round(t - snapshot_offset, 6) for t in beat_times if t >= snapshot_offset - 1e-6]
            downbeats = [round(t - snapshot_offset, 6) for t in downbeats if t >= snapshot_offset - 1e-6]
        else:
            unwarped_offset = float(snapshot.get("source_offset_seconds") or 0.0) - float(clip.warp_slide_seconds or 0.0)
            try:
                input_seconds = _warp_input_seconds(project, clip)
                active = _active_warp_chain(_validate_warp_markers(clip.warp_markers, input_seconds), input_seconds)
                snapshot["beat_times"] = sorted(round(unwarped_offset + _inverse_warp_map_time(t, active), 6) for t in beat_times)
                snapshot["downbeat_times"] = sorted(round(unwarped_offset + _inverse_warp_map_time(t, active), 6) for t in downbeats)
            except ValueError:
                snapshot["beat_times"] = list(beat_times)
                snapshot["downbeat_times"] = list(downbeats)
        clip.warp_source = snapshot
    elif clip.warp_source is not None and str(clip.path) == str(clip.warp_source.get("path")):
        snapshot = dict(clip.warp_source)
        snapshot["beat_times"] = list(beat_times)
        snapshot["downbeat_times"] = list(downbeats)
        clip.warp_source = snapshot
    clip.beat_times = beat_times
    clip.downbeat_times = downbeats
    return round(value, 3)


def _shifted_visible_lyrics(clip: AudioClip, source_offset: float, visible_seconds: float, transform: str, time_scale: float = 1.0) -> list[TimedLyric]:
    """Retime source-relative word timings into the baked visible output segment."""
    shifted: list[TimedLyric] = []
    end_limit = source_offset + visible_seconds
    for word in clip.transcribed_lyrics:
        if word.end < source_offset or word.start > end_limit:
            continue
        start = max(source_offset, float(word.start)) - source_offset
        end = min(end_limit, float(word.end)) - source_offset
        if transform == "reverse":
            start, end = max(0.0, visible_seconds - end), max(0.0, visible_seconds - start)
        elif transform == "stretch":
            start, end = start * time_scale, end * time_scale
        if end <= start:
            continue
        shifted.append(TimedLyric(text=word.text, start=round(start, 6), end=round(end, 6)))
    return sorted(shifted, key=lambda item: item.start)


def _scaled_fade_ticks(project: Project, clip: AudioClip, original_duration_ticks: int, original_seconds: float, output_seconds: float) -> tuple[int, int]:
    """Scale fade positions with stretched content using seconds rather than assuming constant BPM."""
    start = clip.start_ticks
    original_duration = max(1e-9, original_seconds)
    duration_ticks = max(1, int(original_duration_ticks))

    def scale_from_start(ticks: int) -> int:
        if ticks <= 0:
            return 0
        seconds = project.tick_duration_seconds(start, min(ticks, duration_ticks))
        return project.seconds_to_ticks_from(start, seconds / original_duration * output_seconds)

    fade_in = scale_from_start(int(clip.fade_in_ticks or 0))
    fade_out_ticks = int(clip.fade_out_ticks or 0)
    if fade_out_ticks <= 0:
        return fade_in, 0
    fade_out_start_ticks = max(0, duration_ticks - fade_out_ticks)
    fade_out_start_seconds = project.tick_duration_seconds(start, fade_out_start_ticks)
    scaled_start = project.seconds_to_ticks_from(start, fade_out_start_seconds / original_duration * output_seconds)
    new_duration_ticks = project.seconds_to_ticks_from(start, output_seconds)
    return fade_in, max(0, new_duration_ticks - scaled_start)



def _formant_shift(segment: np.ndarray, sample_rate: int, semitones: float) -> np.ndarray:
    """Shift spectral-envelope formants while preserving pitch timing and phase."""
    import librosa
    factor = 2.0 ** (float(semitones) / 12.0)
    n_fft = 2048 if sample_rate >= 16000 else 1024
    hop = n_fft // 4
    freqs = np.linspace(0.0, sample_rate / 2.0, n_fft // 2 + 1)
    output = np.zeros_like(segment)
    for channel in range(segment.shape[1]):
        x = np.ascontiguousarray(segment[:, channel]).astype(np.float32)
        if not np.max(np.abs(x)) > 1e-8:
            continue
        stft = librosa.stft(x, n_fft=n_fft, hop_length=hop, window="hann", center=True)
        magnitude = np.abs(stft)
        phase = stft / np.maximum(magnitude, 1e-12)
        bin_hz = (sample_rate / 2.0) / max(1, magnitude.shape[0] - 1)
        smooth_bins = max(5, int(round(300.0 / max(1.0, bin_hz))))
        if smooth_bins % 2 == 0:
            smooth_bins += 1
        from scipy.ndimage import uniform_filter1d
        envelope = uniform_filter1d(magnitude + 1e-9, size=smooth_bins, axis=0, mode="nearest")
        fine = magnitude / np.maximum(envelope, 1e-9)
        shifted = np.empty_like(envelope)
        for frame in range(envelope.shape[1]):
            shifted[:, frame] = np.interp(freqs / factor, freqs, envelope[:, frame], left=envelope[0, frame], right=envelope[-1, frame])
        rebuilt = librosa.istft((fine * shifted) * phase, hop_length=hop, window="hann", center=True, length=len(x))
        peak_in = float(np.max(np.abs(x)))
        peak_out = float(np.max(np.abs(rebuilt))) if len(rebuilt) else 0.0
        if peak_out > 1e-8:
            rebuilt = rebuilt * min(1.0, peak_in / peak_out)
        output[:, channel] = rebuilt[:len(x)].astype(np.float32)
    return output


def reverse_warped_clip(project: Project, clip: AudioClip, uploads_dir: Path) -> tuple[AudioClip, Path | None, float | None]:
    """Reverse an active-warp clip while keeping the warp editable.

    ACE reverses the complete clip object rather than silently disabling warp: the
    unwarped source, marker positions, fades, and the output trim range are all
    mirrored together while the arrangement position and detected BPM stay fixed.
    The current slide window is baked into the new unwarped reference because a
    bake operation may truthfully commit the exact audible input it reverses.
    """
    segment, sample_rate, source_offset, input_seconds, snapshot = _unwarped_input(project, clip)
    if not np.max(np.abs(segment)) > 1e-7:
        raise ValueError("cannot reverse a silent or empty visible clip segment")
    ordered_before = _validate_warp_markers(clip.warp_markers, input_seconds)
    active_before = _active_warp_chain(ordered_before, input_seconds)
    output_end = float(active_before[-1].target_seconds)

    crop_offset_ticks = _warp_output_crop_offset_ticks(clip)
    graph_origin_ticks = int(clip.start_ticks) - crop_offset_ticks
    crop_start_seconds = project.seconds_between_ticks(graph_origin_ticks, clip.start_ticks)
    crop_duration_seconds = project.tick_duration_seconds(clip.start_ticks, _clip_duration(project, clip))
    crop_end_seconds = crop_start_seconds + crop_duration_seconds
    original_duration_ticks = _clip_duration(project, clip)

    reversed_source = uploads_dir / f"{new_id('clipproc')}_reverse_warp_source.wav"
    _write_pcm24(reversed_source, np.ascontiguousarray(segment[::-1], dtype=np.float32), sample_rate)

    def reversed_times(times: list[float]) -> list[float]:
        values = []
        end_limit = source_offset + input_seconds
        for source_time in times:
            if source_time < source_offset - 0.0005 or source_time > end_limit + 0.0005:
                continue
            relative = min(input_seconds, max(0.0, float(source_time) - source_offset))
            values.append(round(input_seconds - relative, 6))
        return sorted(values)

    reversed_words: list[TimedLyric] = []
    end_limit = source_offset + input_seconds
    for item in snapshot.get("transcribed_lyrics", []) or []:
        word = TimedLyric.model_validate(item)
        if word.end < source_offset or word.start > end_limit:
            continue
        start_rel = min(input_seconds, max(0.0, float(word.start) - source_offset))
        end_rel = min(input_seconds, max(0.0, float(word.end) - source_offset))
        if end_rel - start_rel <= 1e-6:
            continue
        reversed_words.append(word.model_copy(update={
            "start": round(input_seconds - end_rel, 6),
            "end": round(input_seconds - start_rel, 6),
        }))
    reversed_words.sort(key=lambda item: (item.start, item.end))

    reversed_markers: list[WarpMarker] = []
    for marker in ordered_before:
        reversed_markers.append(marker.model_copy(update={
            "source_seconds": round(input_seconds - float(marker.source_seconds), 6),
            "target_seconds": round(output_end - float(marker.target_seconds), 6),
            "target_ticks": None,
        }))
    reversed_markers.sort(key=lambda item: item.source_seconds)

    original_state = {
        "warp_source": copy.deepcopy(clip.warp_source),
        "warp_slide_seconds": clip.warp_slide_seconds,
        "warp_slide_ticks": clip.warp_slide_ticks,
        "fade_in_ticks": clip.fade_in_ticks,
        "fade_out_ticks": clip.fade_out_ticks,
        "offset_ticks": clip.offset_ticks,
        "duration_ticks": clip.duration_ticks,
    }
    try:
        clip.warp_source = {
            **snapshot,
            "path": str(reversed_source),
            "offset_ticks": 0,
            "duration_ticks": project.seconds_to_ticks_from(clip.start_ticks, input_seconds),
            "source_offset_seconds": 0.0,
            "visible_seconds": round(input_seconds, 6),
            "fade_in_ticks": int(snapshot.get("fade_out_ticks") or 0),
            "fade_out_ticks": int(snapshot.get("fade_in_ticks") or 0),
            "beat_times": reversed_times(list(snapshot.get("beat_times") or [])),
            "downbeat_times": reversed_times(list(snapshot.get("downbeat_times") or [])),
            "transcribed_lyrics": [item.model_dump(mode="json") for item in reversed_words],
        }
        clip.warp_slide_seconds = 0.0
        clip.warp_slide_ticks = None
        clip.fade_in_ticks, clip.fade_out_ticks = int(clip.fade_out_ticks or 0), int(clip.fade_in_ticks or 0)

        # A crop [start,end] in the old output graph becomes [T-end,T-start] after
        # reversal. Keeping the same arrangement start/duration therefore makes the
        # previously visible material occupy exactly the same timeline range.
        new_crop_start = max(0.0, output_end - crop_end_seconds)
        clip.offset_ticks = project.seconds_to_ticks_from(graph_origin_ticks, new_crop_start)
        clip.duration_ticks = original_duration_ticks

        updated, output = update_clip_warp_markers(
            project,
            clip,
            reversed_markers,
            uploads_dir,
            previous_markers=ordered_before,
            retarget_implicit_end=False,
        )
    except Exception:
        for field_name, field_value in original_state.items():
            setattr(clip, field_name, field_value)
        reversed_source.unlink(missing_ok=True)
        raise
    history = list(updated.processing_history or [])
    history.append({
        "operation": "reverse",
        "warped": True,
        "source_path": str(reversed_source),
        "input_seconds": round(input_seconds, 6),
        "output_seconds": round(output_end, 6),
        "fades": "swapped",
        "trim_range": "mirrored",
    })
    updated.processing_history = history
    return updated, output, updated.analyzed_bpm


def process_audio_clip(
    project: Project,
    clip: AudioClip,
    operation: str,
    uploads_dir: Path,
    *,
    pitch_semitones: float = 0.0,
    formant_semitones: float = 0.0,
    tempo_factor: float | None = None,
) -> tuple[AudioClip, Path | None, float | None]:
    """Analyze or bake a truthful visible-segment audio transform into a new media file.

    Processing is intentionally segment-exact rather than a fake live effect. Undo restores
    the prior project reference, while the original uploaded media file remains untouched.
    """
    operation = str(operation or "").strip()
    if operation not in AUDIO_CLIP_OPERATIONS:
        raise ValueError("unsupported audio clip operation: " + (operation or "<empty>"))
    if operation == "analyze_tempo":
        bpm = analyze_clip_tempo(project, clip)
        clip.analyzed_bpm = bpm
        if clip.warp_source is not None and (clip.warp_active or str(clip.path) == str(clip.warp_source.get("path"))):
            clip.warp_source = {**clip.warp_source, "analyzed_bpm": bpm}
        return clip, None, bpm
    if clip.warp_active:
        if operation == "reverse":
            return reverse_warped_clip(project, clip, uploads_dir)
        raise ValueError("disable or reset non-destructive warp before baking another audio transform")

    segment, sample_rate, source_offset, visible_seconds = visible_clip_audio(project, clip)
    if not np.max(np.abs(segment)) > 1e-7:
        raise ValueError("cannot process a silent or empty visible clip segment")
    original_duration_ticks = max(1, _clip_duration(project, clip))
    transform = "copy"
    time_scale = 1.0
    output_seconds = visible_seconds
    parameters: dict[str, float | str] = {}

    if operation == "normalize":
        peak = float(np.max(np.abs(segment)))
        target_peak = 10.0 ** (-3.0 / 20.0)
        processed = np.asarray(segment * (target_peak / peak), dtype=np.float32)
        parameters = {"target_peak_dbfs": -3.0, "input_peak_dbfs": round(20.0 * math.log10(peak), 3)}
    elif operation == "reverse":
        processed = np.ascontiguousarray(segment[::-1], dtype=np.float32)
        transform = "reverse"
    elif operation == "pitch_shift":
        semitones = float(pitch_semitones)
        if not math.isfinite(semitones) or not -24.0 <= semitones <= 24.0 or abs(semitones) < 1e-9:
            raise ValueError("pitch shift requires a nonzero semitone amount in [-24, 24]")
        processed = _rubberband(segment, sample_rate, pitch=2.0 ** (semitones / 12.0))
        parameters = {"semitones": semitones, "formant": "preserved"}
    elif operation == "formant_shift":
        semitones = float(formant_semitones)
        if not math.isfinite(semitones) or not -12.0 <= semitones <= 12.0 or abs(semitones) < 1e-9:
            raise ValueError("formant shift requires a nonzero semitone amount in [-12, 12]")
        processed = _formant_shift(segment, sample_rate, semitones)
        parameters = {"semitones": semitones, "pitch": "preserved", "method": "spectral-envelope"}
    else:
        if operation == "time_stretch":
            if tempo_factor is None:
                raise ValueError("time stretch requires tempo_factor")
            factor = float(tempo_factor)
        else:
            source_bpm = clip.analyzed_bpm or analyze_clip_tempo(project, clip)
            clip.analyzed_bpm = source_bpm
            target_bpm = project.bpm_at(clip.start_ticks)
            factor = float(target_bpm) / float(source_bpm)
            parameters = {"analyzed_bpm": source_bpm, "target_project_bpm": round(float(target_bpm), 6)}
        if not math.isfinite(factor) or not 0.5 <= factor <= 2.0 or abs(factor - 1.0) < 1e-9:
            raise ValueError("time stretch factor must differ from 1 and stay within [0.5, 2.0]")
        processed = _rubberband(segment, sample_rate, tempo=factor)
        output_seconds = len(processed) / sample_rate
        time_scale = 1.0 / factor
        transform = "stretch"
        parameters.update({"tempo_factor": round(factor, 9)})

    output = uploads_dir / f"{new_id('clipproc')}_{operation}.wav"
    _write_pcm24(output, processed, sample_rate)

    history = list(getattr(clip, "processing_history", []) or [])
    history.append({
        "operation": operation,
        "source_path": str(_resolve(clip.path)),
        "source_offset_seconds": round(source_offset, 6),
        "visible_seconds": round(visible_seconds, 6),
        **parameters,
    })
    previous_analyzed_bpm = clip.analyzed_bpm
    clip.processing_history = history
    previous_clip_path = clip.path
    clip.path = str(output)
    _clear_clip_owner_render_path(project, clip, previous_clip_path)
    clip.offset_ticks = 0

    if transform == "stretch":
        old_fade_in, old_fade_out = int(clip.fade_in_ticks or 0), int(clip.fade_out_ticks or 0)
        clip.duration_ticks = project.seconds_to_ticks_from(clip.start_ticks, output_seconds)
        fade_in, fade_out = _scaled_fade_ticks(project, clip, original_duration_ticks, visible_seconds, output_seconds)
        clip.fade_in_ticks = fade_in if old_fade_in else 0
        clip.fade_out_ticks = fade_out if old_fade_out else 0
    else:
        clip.duration_ticks = original_duration_ticks
        if transform == "reverse":
            clip.fade_in_ticks, clip.fade_out_ticks = int(clip.fade_out_ticks or 0), int(clip.fade_in_ticks or 0)

    if operation == "align_tempo":
        clip.analyzed_bpm = round(float(parameters["target_project_bpm"]), 3)
    elif operation == "time_stretch" and previous_analyzed_bpm:
        clip.analyzed_bpm = round(float(previous_analyzed_bpm) * float(parameters["tempo_factor"]), 3)
    # Normalize/reverse/pitch shifting do not change the underlying beat rate.

    def retimed(times: list[float]) -> list[float]:
        values = []
        end_limit = source_offset + visible_seconds
        for source_time in times:
            if source_time < source_offset or source_time > end_limit:
                continue
            relative = float(source_time) - source_offset
            if transform == "reverse":
                relative = max(0.0, visible_seconds - relative)
            elif transform == "stretch":
                relative *= time_scale
            values.append(round(relative, 6))
        return sorted(values)
    clip.beat_times = retimed(list(clip.beat_times or []))
    clip.downbeat_times = retimed(list(clip.downbeat_times or []))
    clip.transcribed_lyrics = _shifted_visible_lyrics(clip, source_offset, visible_seconds, transform, time_scale)
    clip.warp_slide_seconds = 0.0
    clip.warp_slide_ticks = None
    if transform == "copy":
        if clip.warp_source is not None:
            clip.warp_source = _warp_snapshot(project, clip)
    else:
        clip.warp_source = None
        clip.warp_markers = []
    if previous_clip_path and str(previous_clip_path) != str(output):
        cleanup_superseded_generated_wav(project, previous_clip_path, managed_dir=uploads_dir)
    return clip, output, clip.analyzed_bpm




def auto_analyze_clip_on_placement(project: Project, clip: AudioClip) -> None:
    """Best-effort placement analysis for imported/generated audio clips.

    ACE exposes detected beats/downbeats for ordinary clips while automatic BPM is only
    reference metadata for clips at least one minute long. Analysis failure is silent;
    users can run Analyze Tempo manually for an actionable error.
    """
    if clip.beat_times and clip.downbeat_times and clip.analyzed_bpm is not None:
        return
    previous_bpm = clip.analyzed_bpm
    try:
        duration_seconds = project.tick_duration_seconds(clip.start_ticks, clip.duration_ticks or 0)
        analyzed = analyze_clip_tempo(project, clip)
        clip.analyzed_bpm = analyzed if duration_seconds >= 60.0 and previous_bpm is None else previous_bpm
    except Exception:
        clip.analyzed_bpm = previous_bpm


def auto_analyze_long_clip_tempo(project: Project, clip: AudioClip) -> None:
    """Backward-compatible internal alias for placement-time clip analysis."""
    auto_analyze_clip_on_placement(project, clip)

def set_clip_analyzed_bpm(clip: AudioClip, bpm: float | None) -> None:
    """Set or clear the clip's reference-only analyzed BPM.

    The value is documented as analysis metadata: it must never alter playback or
    warping by itself. Invalid/nonfinite values are rejected instead of silently
    becoming meaningless badge text.
    """
    if bpm is None:
        clip.analyzed_bpm = None
    else:
        value = float(bpm)
        if not math.isfinite(value) or value < 30.0 or value > 300.0:
            raise ValueError("analyzed BPM must be blank or a finite value between 30 and 300")
        clip.analyzed_bpm = value
    if clip.warp_source is not None and (clip.warp_active or str(clip.path) == str(clip.warp_source.get("path"))):
        clip.warp_source = {**clip.warp_source, "analyzed_bpm": clip.analyzed_bpm}

def vocal_midi_track_from_clip(project: Project, clip: AudioClip) -> tuple[Track, dict]:
    """Convert the exact visible clip segment into aligned editable vocal notes.

    Pitch extraction is mandatory and must come from the real audio. Corrected clip lyric
    rows are preferred evidence for the exact visible segment; only when no corrected word
    is visible does conversion fall back to fresh ASR. ASR failure leaves notes blank and
    is reported rather than inventing placeholders.
    """
    segment, sample_rate, source_offset_seconds, visible_seconds = visible_clip_audio(project, clip)
    if not len(segment) or not np.max(np.abs(segment)) > 1e-7:
        raise ValueError("cannot convert a silent or empty visible clip segment to MIDI")
    from bdf_studio.importers.audio import (
        assign_lyrics_to_notes,
        audio_to_midi_notes,
        transcribe_lyric_words,
    )

    with tempfile.TemporaryDirectory(prefix="bdf-studio-vocal-midi-") as raw:
        excerpt = Path(raw) / "visible-vocal.wav"
        _write_pcm24(excerpt, segment, sample_rate)
        raw_notes = audio_to_midi_notes(excerpt, project)
        if not raw_notes:
            raise ValueError("no stable monophonic pitch contour found in the visible clip segment")
        words = []
        lyric_language = "en"
        lyric_error = None
        lyric_source = "fresh_asr"
        corrected_visible_count = 0
        corrected_total_count = len(clip.transcribed_lyrics or [])
        if corrected_total_count:
            # Clip lyric rows are user-correctable evidence in source-audio time. Prefer
            # those corrections over a second ASR guess so fixing a wrong recognized word
            # actually propagates into the editable score and its regenerated phonemes.
            corrected_words = []
            for item in clip.transcribed_lyrics:
                start = float(item.start) - float(source_offset_seconds)
                end = float(item.end) - float(source_offset_seconds)
                if end <= 0.0 or start >= float(visible_seconds):
                    continue
                start = max(0.0, start)
                end = min(float(visible_seconds), end)
                if end - start <= 1e-6:
                    continue
                corrected_words.append({"text": item.text, "start": start, "end": end})
            corrected_visible_count = len(corrected_words)
            if corrected_words:
                words = corrected_words
                lyric_source = "corrected_clip_words"
                lyric_text = "".join(str(word["text"]) for word in corrected_words)
                lyric_language = "zh" if any("\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff" for char in lyric_text) else "en"
        if not words:
            try:
                words, lyric_language = transcribe_lyric_words(excerpt)
            except Exception as exc:
                lyric_error = str(exc)

    clip_start_seconds = project.ticks_to_seconds(clip.start_ticks)
    notes = []
    for note in raw_notes:
        # audio_to_midi_notes intentionally measured the excerpt from zero. Convert those
        # relative seconds back through the tempo map, then re-anchor them at the clip's
        # actual arrangement position so piecewise/linear tempo maps remain correct.
        relative_start_seconds = project.ticks_to_seconds(note.start_ticks)
        relative_end_seconds = project.ticks_to_seconds(note.start_ticks + note.duration_ticks)
        start_ticks = clip.start_ticks + project.seconds_to_ticks_from(clip.start_ticks, relative_start_seconds)
        end_ticks = clip.start_ticks + project.seconds_to_ticks_from(clip.start_ticks, relative_end_seconds)
        note.start_ticks = start_ticks
        note.duration_ticks = max(1, end_ticks - start_ticks)
        notes.append(note)

    assigned = 0
    if words:
        project_words = [
            {"text": str(word["text"]), "start": float(word["start"]) + clip_start_seconds, "end": float(word["end"]) + clip_start_seconds}
            for word in words
        ]
        assigned = assign_lyrics_to_notes(notes, project_words, project, lyric_language)
        if not assigned:
            lyric_error = "transcribed lyrics could not be aligned to the extracted melody"

    source_name = clip.label or Path(clip.path).stem or "audio clip"
    track = project.add_track(
        Track(
            name=f"Vocal MIDI — {source_name}",
            type=TrackType.VOCAL,
            color="#9fd7ff",
            language=lyric_language,
        )
    )
    track.notes = sorted(notes, key=lambda item: (item.start_ticks, item.pitch))
    provenance = {
        "clip_id": clip.id,
        "source_path": str(_resolve(clip.path)),
        "track_id": track.id,
        "note_count": len(notes),
        "lyric_language": lyric_language if words else None,
        "lyric_word_count": len(words),
        "assigned_word_count": assigned,
        "lyric_error": lyric_error,
        "lyric_source": lyric_source if words else None,
        "corrected_clip_word_count": corrected_total_count,
        "corrected_visible_word_count": corrected_visible_count,
    }
    conversions = list(project.metadata.get("vocal_midi_conversions", []))
    conversions.append(provenance)
    project.metadata["vocal_midi_conversions"] = conversions
    return track, provenance

def project_tempo_signature(project: Project) -> tuple:
    return (
        round(float(project.bpm), 8),
        tuple(
            (
                int(point.ticks),
                round(float(point.bpm), 8),
                str(point.curve or "step"),
                None if point.curve_mid_bpm is None else round(float(point.curve_mid_bpm), 8),
            )
            for point in project.normalized_tempo_map()
        ),
    )


def retarget_warp_markers_for_tempo_change(old_project: Project, new_project: Project, uploads_dir: Path) -> list[Path]:
    """Re-render active warp proxies when timing geometry changes.

    Marker targets and single-marker slides are durable musical tick positions. This
    covers explicit project tempo edits and also arrangement movement across a
    nonlinear tempo map: although the tempo map itself is unchanged, moving the warp
    graph origin changes the seconds represented by the same relative ticks. Movement
    under a constant tempo produces identical seconds and therefore no re-render.

    Legacy markers without durable target ticks are interpreted through the pre-edit
    project/clip geometry at the moment of transition. Older projects whose timing
    was already changed before this metadata existed cannot be recovered retroactively.
    """
    outputs: list[Path] = []
    pre_existing_paths = {Path(c.path) for t in new_project.tracks for c in t.clips if c.path}
    mutated_clips: list[tuple[AudioClip, dict[str, Any]]] = []
    track_render_snapshots = [(track, track.render_path) for track in new_project.tracks]
    try:
        for new_track in new_project.tracks:
            old_track = next((item for item in old_project.tracks if item.id == new_track.id), None)
            if old_track is None:
                continue
            for clip in new_track.clips:
                if not clip.warp_active or not clip.warp_markers:
                    continue
                old_clip = next((item for item in old_track.clips if item.id == clip.id), None)
                if old_clip is None or not old_clip.warp_markers:
                    continue
                # This hook exists only for timing-geometry changes. Whole-project
                # saves also carry deliberate user edits such as undoing a marker drag;
                # those edits must round-trip verbatim instead of being overwritten
                # from the server's pre-save marker positions.
                if project_tempo_signature(old_project) == project_tempo_signature(new_project) and warp_graph_origin_ticks(old_clip) == warp_graph_origin_ticks(clip):
                    continue
                old_markers = {item.id: item for item in old_clip.warp_markers}
                reference_slide = float(old_clip.warp_slide_seconds or 0.0)
                slide_ticks = old_clip.warp_slide_ticks
                if slide_ticks is None and abs(reference_slide) > 1e-9:
                    slide_ticks = warp_target_ticks(old_project, old_clip, reference_slide)
                if slide_ticks is None or abs(float(slide_ticks)) <= 1e-9:
                    new_slide_seconds = 0.0
                    new_slide_ticks = None
                else:
                    new_slide_seconds = round(warp_target_seconds(new_project, clip, float(slide_ticks)), 6)
                    new_slide_ticks = round(float(slide_ticks), 6)
                slide_timing_changed = abs(new_slide_seconds - reference_slide) > 0.0005
                slide_metadata_refresh = old_clip.warp_slide_ticks != new_slide_ticks

                input_seconds = _warp_input_seconds(new_project, clip)
                end_was_implicit = _warp_end_is_implicit(old_clip.warp_markers, input_seconds)
                rebased: list[WarpMarker] = []
                timing_changed = slide_timing_changed
                metadata_refresh = slide_metadata_refresh
                for marker in clip.warp_markers:
                    reference = old_markers.get(marker.id, marker)
                    # Durable ticks in the incoming project are user-authored musical
                    # intent. Fall back to the pre-edit marker only for legacy data
                    # that does not yet carry target_ticks.
                    ticks = marker.target_ticks if marker.target_ticks is not None else reference.target_ticks
                    if ticks is None:
                        ticks = warp_target_ticks(old_project, old_clip, reference.target_seconds)
                    target_seconds = warp_target_seconds(new_project, clip, ticks)
                    timing_changed = timing_changed or abs(target_seconds - reference.target_seconds) > 0.0005
                    metadata_refresh = metadata_refresh or reference.target_ticks is None or marker.target_ticks is None or abs(float(ticks) - float(marker.target_ticks)) > 0.01
                    rebased.append(marker.model_copy(update={
                        "target_seconds": round(target_seconds, 6),
                        "target_ticks": round(float(ticks), 6),
                    }))

                if end_was_implicit:
                    end_index = next((index for index in range(len(rebased) - 1, -1, -1) if abs(float(rebased[index].source_seconds) - input_seconds) <= 0.0005), None)
                    if end_index is not None:
                        natural_end = _natural_warp_end_target(rebased, input_seconds)
                        timing_changed = timing_changed or abs(natural_end - float(rebased[end_index].target_seconds)) > 0.0005
                        rebased[end_index] = rebased[end_index].model_copy(update={"target_seconds": natural_end})

                snapshot = _snapshot_warp_clip_state(clip)
                mutated_clips.append((clip, snapshot))
                clip.warp_slide_seconds = new_slide_seconds
                clip.warp_slide_ticks = new_slide_ticks
                if not timing_changed:
                    if metadata_refresh:
                        clip.warp_markers = rebased
                    continue
                _, output = update_clip_warp_markers(
                    new_project,
                    clip,
                    rebased,
                    uploads_dir,
                    previous_markers=old_clip.warp_markers,
                    materialize_slide_pin=False,
                )
                outputs.append(output)
    except BaseException:
        for prev_clip, prev_snapshot in reversed(mutated_clips):
            _restore_warp_clip_state(prev_clip, prev_snapshot)
        for track, prev_render_path in track_render_snapshots:
            track.render_path = prev_render_path
        for out_path in outputs:
            if out_path is not None and out_path not in pre_existing_paths:
                try:
                    out_path.unlink(missing_ok=True)
                except OSError:
                    pass
        raise
    return outputs

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import soundfile as sf

from bdf_studio.core.audio import write_wav
from bdf_studio.core.models import (
    AudioClip,
    Project,
    TimedLyric,
    Track,
    TrackType,
    clear_orphaned_media_render_path,
    new_id,
)
from bdf_studio.exporters.master import _resolve, _track_audio_buffers


def _clip_end_ticks(clip: AudioClip) -> int:
    if clip.duration_ticks is None or clip.duration_ticks <= 0:
        raise ValueError("consolidation requires clips with measured finite durations")
    return clip.start_ticks + clip.duration_ticks


def _validate_selection(project: Project, track: Track, clip_ids: list[str]) -> list[AudioClip]:
    if track.type not in {TrackType.AUDIO, TrackType.ACCOMPANIMENT}:
        raise ValueError("audio consolidation requires audio or accompaniment clips; vocal/MIDI clips are not eligible")
    unique_ids = list(dict.fromkeys(clip_ids))
    if not unique_ids:
        raise ValueError("select at least one audio clip to consolidate")
    selected: list[AudioClip] = []
    missing: list[str] = []
    for clip_id in unique_ids:
        clip = next((item for item in track.clips if item.id == clip_id), None)
        if clip is None:
            missing.append(clip_id)
        else:
            selected.append(clip)
    if missing:
        raise ValueError(f"clip not found on selected track: {missing[0]}")
    if any(clip.disabled for clip in selected):
        raise ValueError("enable disabled clips before consolidating them")
    intervals = sorted((clip.start_ticks, _clip_end_ticks(clip), clip.id) for clip in selected)
    selected_ids = {clip.id for clip in selected}
    for start, end, _clip_id in intervals:
        for other in track.clips:
            if other.id in selected_ids or other.disabled:
                continue
            if other.duration_ticks is not None:
                overlaps = start < other.start_ticks + other.duration_ticks and end > other.start_ticks
            else:
                # Durationless clips extend to their physical source end. Measure that
                # end instead of pretending overlap semantics are known.
                try:
                    info = sf.info(str(_resolve(other.path)))
                    if info.samplerate <= 0:
                        raise ValueError("invalid sample rate")
                    source_seconds = info.frames / info.samplerate
                except Exception as exc:
                    raise ValueError(f"cannot validate overlap with unselected durationless clip {other.id}: unreadable audio") from exc
                source_offset_seconds = project.seconds_between_ticks(other.start_ticks - other.offset_ticks, other.start_ticks)
                other_start_seconds = project.ticks_to_seconds(other.start_ticks)
                other_end_seconds = other_start_seconds + max(0.0, source_seconds - source_offset_seconds)
                overlaps = project.ticks_to_seconds(start) < other_end_seconds and project.ticks_to_seconds(end) > other_start_seconds
            if overlaps:
                raise ValueError("selected clips overlap an unselected clip; consolidate the overlapping group together or move it first")
    return sorted(selected, key=lambda clip: (clip.start_ticks, clip.id))


def _selection_groups(project: Project, clip_ids: list[str]) -> list[tuple[Track, list[AudioClip]]]:
    """Resolve flat clip ids into validated per-track consolidation groups."""
    unique_ids = list(dict.fromkeys(str(item) for item in clip_ids if str(item).strip()))
    if not unique_ids:
        raise ValueError("select at least one audio clip to consolidate")
    grouped: dict[str, tuple[Track, list[str]]] = {}
    for clip_id in unique_ids:
        owner = next((track for track in project.tracks if any(clip.id == clip_id for clip in track.clips)), None)
        if owner is None:
            raise ValueError(f"clip not found in project: {clip_id}")
        if owner.type not in {TrackType.AUDIO, TrackType.ACCOMPANIMENT}:
            raise ValueError("audio consolidation requires audio or accompaniment clips; vocal/MIDI clips are not eligible")
        grouped.setdefault(owner.id, (owner, []))[1].append(clip_id)
    return [(track, _validate_selection(project, track, ids)) for track, ids in grouped.values()]


def _visible_source_offset_seconds(project: Project, clip: AudioClip) -> float:
    return project.seconds_between_ticks(clip.start_ticks - clip.offset_ticks, clip.start_ticks)


def _remapped_consolidated_lyrics(project: Project, selected: list[AudioClip], start_ticks: int) -> list[TimedLyric]:
    """Map source-audio lyric timings into the baked consolidated clip timeline."""
    remapped: list[TimedLyric] = []
    for clip in selected:
        source_offset = _visible_source_offset_seconds(project, clip)
        visible_seconds = project.tick_duration_seconds(clip.start_ticks, int(clip.duration_ticks or 0))
        placement_seconds = project.seconds_between_ticks(start_ticks, clip.start_ticks)
        visible_end = source_offset + visible_seconds
        for word in clip.transcribed_lyrics:
            start = max(source_offset, float(word.start)) - source_offset
            end = min(visible_end, float(word.end)) - source_offset
            if end - start <= 1e-6:
                continue
            remapped.append(TimedLyric(
                text=word.text,
                start=round(placement_seconds + start, 6),
                end=round(placement_seconds + end, 6),
            ))
    return sorted(remapped, key=lambda item: (item.start, item.end, item.text))


def _bounce_selection(project: Project, track: Track, selected: list[AudioClip], output_dir: Path, sample_rate: int) -> tuple[AudioClip, Path]:
    selected_ids = {clip.id for clip in selected}
    isolated = track.model_copy(deep=True)
    # Track insert effects remain live mixer processing on the consolidated lane.
    # Baking them while leaving them active would double-process the replacement clip
    # and would also be wrong for unselected clips sharing that lane.
    isolated.effects = []
    isolated.clips = [clip.model_copy(deep=True) for clip in selected]
    buffers = _track_audio_buffers(project, isolated, sample_rate, apply_track_mixdown=False, clip_ids=selected_ids, preserve_tail=False)
    if not buffers:
        raise ValueError("selected clips contain no decodable audible audio")
    max_len = max((len(data) for data, _rate in buffers), default=0)
    all_mono = all(data.ndim == 1 or data.shape[1] == 1 for data, _rate in buffers)
    channels = 1 if all_mono else 2
    mixed = np.zeros((max_len, channels), dtype=np.float32)
    mono_scale = np.float32(1.0 / math.sqrt(2.0))
    for data, rate in buffers:
        if rate != sample_rate:
            raise ValueError("internal consolidation resampling mismatch")
        if channels == 1:
            mono = data[:, None] if data.ndim == 1 else data[:, :1]
            mixed[:len(mono), :1] += mono
        else:
            if data.ndim == 1:
                scaled = data * mono_scale
                data = np.column_stack([scaled, scaled])
            elif data.shape[1] == 1:
                scaled = data[:, 0] * mono_scale
                data = np.column_stack([scaled, scaled])
            mixed[:len(data), :2] += data[:, :2]
    start_ticks = min(clip.start_ticks for clip in selected)
    end_ticks = max(_clip_end_ticks(clip) for clip in selected)
    if end_ticks <= start_ticks:
        raise ValueError("selected clips resolve to an empty consolidation range")
    start_sample = int(round(project.ticks_to_seconds(start_ticks) * sample_rate))
    end_sample = int(round(project.ticks_to_seconds(end_ticks) * sample_rate))
    if end_sample <= start_sample:
        raise ValueError("selected clips resolve to an empty audio range")
    if len(mixed) < end_sample:
        padding = np.zeros((end_sample - len(mixed), channels), dtype=np.float32)
        mixed = np.concatenate([mixed, padding], axis=0) if len(mixed) else padding
    bounced = np.array(mixed[start_sample:end_sample], dtype=np.float32, copy=True)
    if not len(bounced) or not np.isfinite(bounced).all():
        raise ValueError("consolidation produced invalid audio")
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"consolidated-{new_id('clip')}.wav"
    write_wav(output, bounced, sample_rate, normalize=False)
    label_parts = [clip.label or Path(clip.path).stem for clip in selected[:3]]
    label = " + ".join(part for part in label_parts if part) or "Consolidated audio"
    consolidated = AudioClip(
        path=str(output),
        start_ticks=start_ticks,
        duration_ticks=end_ticks - start_ticks,
        offset_ticks=0,
        label=label if len(selected) <= 3 else f"{label} +{len(selected) - 3}",
        transcribed_lyrics=_remapped_consolidated_lyrics(project, selected, start_ticks),
        processing_history=[{
            "operation": "consolidate",
            "source_clip_ids": [clip.id for clip in selected],
            "sample_rate": sample_rate,
            "baked": ["trim", "clip_gain", "manual_fades", "automatic_selected_clip_crossfades", "rendered_warp_or_processing_proxy"],
            "not_baked": ["track_volume", "track_pan", "track_mix_automation", "track_insert_effects"],
        }],
    )
    return consolidated, output


def consolidate_project_clips(project: Project, clip_ids: list[str], output_dir: Path, sample_rate: int = 48000) -> list[tuple[Track, AudioClip, Path]]:
    """Atomically consolidate selected clips independently on each owning audio track.

    BDF Studio semantics are intentionally not a cross-track merge: simultaneous selected
    clips remain on their original Audio/Accompaniment lanes. Each affected lane gets
    one pre-fader PCM clip replacing exactly the selected clips on that lane, while
    unselected lanes and clips are untouched. All groups are validated and rendered
    before any project mutation, so a validation/render failure cannot partially
    rewrite the arrangement.
    """
    groups = _selection_groups(project, clip_ids)
    rendered: list[tuple[Track, list[AudioClip], AudioClip, Path]] = []
    for track, selected in groups:
        consolidated, output = _bounce_selection(project, track, selected, output_dir, sample_rate)
        rendered.append((track, selected, consolidated, output))

    results: list[tuple[Track, AudioClip, Path]] = []
    for track, selected, consolidated, output in rendered:
        selected_ids = {clip.id for clip in selected}
        removed_paths = [clip.path for clip in selected]
        track.clips = [clip for clip in track.clips if clip.id not in selected_ids]
        track.clips.append(consolidated)
        track.clips.sort(key=lambda clip: (clip.start_ticks, clip.id))
        clear_orphaned_media_render_path(track, removed_paths)
        results.append((track, consolidated, output))
    return results


def consolidate_track_clips(project: Project, track: Track, clip_ids: list[str], output_dir: Path, sample_rate: int = 48000) -> tuple[AudioClip, Path]:
    """Render selected same-track clips into one pre-fader PCM clip.

    The bounce intentionally excludes track volume/pan/automation because those remain
    live mixer controls. Clip trims, clip gain, fades, automatic selected-clip
    crossfades, editable lyric timings, and already-rendered warp/processing proxy
    audio are baked. Track insert effects stay live rather than being baked and then
    applied a second time. Gaps are preserved as silence. Summing is raw floating-point
    mixdown rather than a hidden loudness normalize; PCM encoding clips exactly like
    the eventual output path.
    """
    missing = next((clip_id for clip_id in clip_ids if not any(clip.id == clip_id for clip in track.clips)), None)
    if missing is not None:
        raise ValueError(f"clip not found on selected track: {missing}")
    results = consolidate_project_clips(project, clip_ids, output_dir, sample_rate)
    for result_track, consolidated, output in results:
        if result_track.id == track.id:
            return consolidated, output
    raise ValueError("selected clips resolve to an empty consolidation range")

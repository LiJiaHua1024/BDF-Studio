from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from pydantic import ValidationError

from bdf_studio.core.audio import read_audio
from bdf_studio.core.audio_editing import auto_analyze_clip_on_placement, vocal_midi_track_from_clip
from bdf_studio.core.audio_file_imports import probe_audio_file
from bdf_studio.core.breath import BreathProcessingResult, apply_breath_events, load_reference_audio
from bdf_studio.core.chords import expanded_chord_events
from bdf_studio.core.diagnostics import (
    extract_f0,
    rendered_vocal_acoustic_metrics,
    write_acoustic_metrics,
    write_diagnostic,
    write_f0_json,
)
from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.editing import (
    set_automation_lane as set_automation_lane_operation,
)
from bdf_studio.core.editing import (
    update_track as update_track_operation,
)
from bdf_studio.core.editing import validate_project
from bdf_studio.core.enhance_replace import (
    apply_enhancement_replacement,
    snapshot_contributing_sources,
    validate_replacement_snapshot,
)
from bdf_studio.core.expression import (
    apply_air_envelope,
    apply_dynamic_envelope,
    apply_energy_envelope,
    apply_falsetto_envelope,
    apply_note_velocity,
    apply_tension_envelope,
)
from bdf_studio.core.instrument_unison import validate_instrument_unison
from bdf_studio.core.instruments import AI_INSTRUMENTS
from bdf_studio.core.keydetect import detect_audio_key, valid_user_keyscale
from bdf_studio.core.models import (
    AudioClip,
    ChordClip,
    ChordEvent,
    EnvelopePoint,
    Note,
    Phoneme,
    Project,
    RenderJob,
    RenderJobStatus,
    RenderMode,
    TimedLyric,
    Track,
    TrackType,
    UnisonVoice,
    new_id,
)
from bdf_studio.core.open_catalog import CatalogInstaller
from bdf_studio.core.phonemes import (
    PhonemeError,
    track_allows_flexible_phoneme_timing,
    validate_phoneme_inventory,
    validate_phoneme_timing,
)
from bdf_studio.core.platform_utils import (
    atomic_replace,
    atomic_write_text,
    env_get,
    ffmpeg_install_hint,
    read_text_shared,
    safe_project_id,
    sanitize_filename_component,
    subprocess_no_window_kwargs,
)
from bdf_studio.core.project_locks import (
    _ASYNC_LOCK_OWNER,
    _reentrant_file_lock,
)
from bdf_studio.core.project_locks import (
    async_project_mutation_lock as async_project_mutation_lock,
)
from bdf_studio.core.project_locks import (
    project_mutation_lock as project_mutation_lock,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.render_fingerprint import instrument_render_input_hash, vocal_render_input_hash
from bdf_studio.core.runtime_diagnostics import _redact_string_paths
from bdf_studio.core.score_range import slice_project_score_range
from bdf_studio.core.sound_pool import (
    delete_pool_entry,
    pool_root,
    record_pool_entry,
)
from bdf_studio.core.soundloop import (
    apply_loop_ready_crossfade,
    beat_quantized_duration_seconds,
    validate_loop_crossfade_ms,
)
from bdf_studio.core.speech import (
    SpeechStoryboardRow,
    parse_speech_script,
    validate_storyboard_rows,
)
from bdf_studio.core.unison import mix_unison_layers, validate_unison
from bdf_studio.core.vocal_rendering import (
    ClipLocalRenderUnsupported,
    VocalClipRenderSpec,
    audio_cache_file_valid,
    breaths_outside_clip_render_spans,
    build_independent_vocal_mix,
    build_vocal_clip_render_plan,
    position_vocal_clip_audio,
    vocal_clip_render_preroll_seconds,
)
from bdf_studio.core.voice_library import (
    DEFAULT_PREMADE_VOICE_ID,
    LEGACY_PREMADE_VOICE_ALIASES,
    VoiceProfile,
    premade_voice_profiles,
)
from bdf_studio.engines.acemusic_flash import (
    AceMusicFlashClient,
    fit_wav_to_duration,
)
from bdf_studio.engines.acemusic_flash import (
    generate_audio_file as generate_flash_audio_file,
)
from bdf_studio.engines.acestep import (
    ACEStepEngine,
    normalize_complete_track_classes,
    normalize_custom_instrument_text,
    normalize_extract_track_name,
    normalize_instrument_track_name,
)
from bdf_studio.engines.diffsinger import DiffSingerEngine, validate_speaker_mix
from bdf_studio.engines.fixture import (
    FixtureMusicEngine,
    FixtureSpeechEngine,
    FixtureVocalEngine,
    fixture_enabled,
    fixture_separate_stems,
)
from bdf_studio.engines.midi_ddsp import MidiDDSPEngine
from bdf_studio.engines.processes import CancellationToken, JobCancelled
from bdf_studio.engines.separation import DemucsStemSeparator
from bdf_studio.engines.soulx import SoulXSingerEngine
from bdf_studio.engines.soulx_worker import _probe_cuda_sm_major
from bdf_studio.engines.speech import PiperSpeechEngine
from bdf_studio.engines.vram import vram_manager
from bdf_studio.exporters.abc_score import project_to_abc
from bdf_studio.exporters.master import render_master_context_input, render_master_range_input

from .events import event_bus

logger = logging.getLogger(__name__)

_TERMINAL_JOB_STATUSES = frozenset({RenderJobStatus.COMPLETED, RenderJobStatus.FAILED, RenderJobStatus.CANCELED})


def _sync_job_fields(dst: RenderJob, src: RenderJob) -> None:
    """Update a live RenderJob in-place without replacing the instance held by running tasks."""
    if dst is src:
        return
    snapshot = src.model_copy(deep=True)
    for field_name in type(dst).model_fields:
        setattr(dst, field_name, getattr(snapshot, field_name))


def _job_monotonic_key(job: RenderJob) -> tuple:
    """Monotonic precedence key so concurrent ledger writes never regress job progress."""
    if job.status in _TERMINAL_JOB_STATUSES:
        rank = 2
    elif job.status == RenderJobStatus.RUNNING:
        rank = 1
    else:
        rank = 0
    return (
        rank,
        1 if job.finished_at is not None else 0,
        round(float(job.progress or 0.0), 6),
        len(job.clip_progress or {}),
        1 if job.output_path else 0,
        1 if job.diagnostic_path else 0,
        1 if job.acoustic_metrics_path else 0,
        1 if job.predicted_f0_path else 0,
    )


_REST_LYRIC_TOKENS = frozenset({"", "-", "_", "sp", "ap", "sil", "pau", "br"})


def _has_singable_content(notes: list[Note]) -> bool:
    """Return True when at least one active note carries non-rest lyrics or phonemes."""
    for note in notes:
        lyric = str(getattr(note, "lyric", "") or "").strip().lower()
        if lyric not in _REST_LYRIC_TOKENS:
            return True
        for phoneme in getattr(note, "phonemes", ()) or ():
            symbol = str(getattr(phoneme, "symbol", "") or "").strip().lower()
            if symbol and symbol not in _REST_LYRIC_TOKENS:
                return True
    return False


def first_vocal_notes(project: Project):
    """Return sounding notes from the first vocal track with active clip content."""
    for track in project.vocal_tracks():
        notes = track.active_vocal_notes()
        if notes:
            return notes
    return []



def _path_identity(path: str) -> str:
    try:
        return str(Path(path).resolve())
    except OSError:
        return str(path)


def postprocess_generated_sound(path: Path, pitch_semitones: float, loudness: float, target_duration_seconds: float | None = None) -> None:
    """Apply real pitch/gain postprocessing and fit the exact requested duration."""
    filters = []
    pitch = float(pitch_semitones)
    gain = float(loudness)
    info = sf.info(str(path))
    target_frames = int(info.frames)
    if target_duration_seconds is not None:
        if not math.isfinite(float(target_duration_seconds)) or float(target_duration_seconds) <= 0:
            raise ValueError("generated-sound target duration must be positive")
        target_frames = int(round(float(target_duration_seconds) * float(info.samplerate)))
    if target_frames <= 0:
        raise ValueError("generated-sound target duration must be positive")
    duration_fit_needed = target_frames != int(info.frames)
    if abs(pitch) > 1e-9:
        ratio = 2.0 ** (pitch / 12.0)
        filters.append(
            f"rubberband=pitch={ratio:.9f}:transients=crisp:formant=preserved:pitchq=quality:channels=together"
        )
    if abs(gain - 1.0) > 1e-9:
        filters.append(f"volume={gain:.9f}")
    if not filters and not duration_fit_needed:
        return
    if abs(pitch) > 1e-9 and int(info.frames) >= target_frames:
        # ffmpeg's Rubber Band filter can drop a small processing tail. Pad the
        # finite input before pitch conversion, then trim back so the preserved
        # tail is real processed audio rather than digital silence. A looped
        # short reference already has future real audio, so it needs no pad.
        filters.insert(0, f"apad=pad_len={max(1, info.samplerate // 2)}")
    if abs(pitch) > 1e-9 or duration_fit_needed:
        filters.append(f"atrim=end_sample={int(target_frames)}")
    temporary = path.with_name(f".{path.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.postprocess.wav")
    temporary.unlink(missing_ok=True)
    input_args = ["-stream_loop", "-1"] if int(info.frames) < target_frames else []
    try:
        completed = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-v", "error", "-y", *input_args, "-i", str(path),
                "-af", ",".join(filters), "-c:a", "pcm_s24le", str(temporary),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        if completed.returncode != 0 or not temporary.exists() or temporary.stat().st_size <= 44:
            detail = (completed.stderr or "generated-sound postprocessing failed").strip()
            if "No such filter" in detail or "rubberband" in detail:
                detail = f"{detail}; {ffmpeg_install_hint('librubberband')}"
            raise ValueError(detail)
        processed_info = sf.info(str(temporary))
        if int(processed_info.frames) != int(target_frames):
            raise ValueError("generated-sound postprocessing changed the output duration")
        atomic_replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _fold_loop_ready_crossfade(path: Path, loop_seconds: float, crossfade_ms: float) -> None:
    """Fold the postprocessed extended tail over the head and cut to the exact loop length."""
    audio, sample_rate = read_audio(path)
    loop_frames = int(round(float(loop_seconds) * int(sample_rate)))
    folded = apply_loop_ready_crossfade(audio, sample_rate, loop_frames, float(crossfade_ms))
    temporary = path.with_name(f".{path.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.loopfold.wav")
    temporary.unlink(missing_ok=True)
    try:
        sf.write(str(temporary), folded, sample_rate, subtype="PCM_24")
        if int(sf.info(str(temporary)).frames) != int(loop_frames):
            raise ValueError("loop-ready folding changed the output duration")
        atomic_replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def validate_sound_reference(path_value: str, snapshot_root: Path) -> tuple[str, float]:
    """Validate then snapshot one bounded reference file for durable queued execution."""
    path = Path(path_value)
    if not path.exists() or not path.is_file():
        raise ValueError("sound reference audio file does not exist")
    if path.stat().st_size > 10 * 1024 * 1024:
        raise ValueError("sound reference audio must be at most 10 MB")
    probe_audio_file(path, decode_exact=True)
    payload = path.read_bytes()
    if len(payload) > 10 * 1024 * 1024:
        raise ValueError("sound reference audio must be at most 10 MB")
    digest = hashlib.sha256(payload).hexdigest()
    snapshot_root.mkdir(parents=True, exist_ok=True)
    snapshot = snapshot_root / f"{digest}.wav"
    # Decode the exact immutable payload bytes, not the still-user-writable
    # original path, so a concurrent mutation cannot change what this job will
    # consume after validation. Store PCM rather than the original container so
    # ffmpeg-only formats such as APE remain valid inputs to the local backend.
    suffix = path.suffix.lower() if len(path.suffix) <= 16 else ".wav"
    source_copy = snapshot_root / f"input-{digest}-{time.time_ns()}{suffix}"
    source_copy.write_bytes(payload)
    try:
        decoded, sample_rate = read_audio(source_copy)
    finally:
        source_copy.unlink(missing_ok=True)
    frames = int(decoded.shape[0] if getattr(decoded, "ndim", 1) > 1 else len(decoded))
    duration = frames / float(sample_rate)
    if duration <= 0 or duration > 30.0:
        raise ValueError("sound reference audio must be longer than zero and at most 30 seconds")
    temporary = snapshot_root / f"decode-{digest}-{time.time_ns()}.wav"
    try:
        sf.write(str(temporary), decoded, sample_rate, subtype="PCM_24")
        atomic_replace(temporary, snapshot)
    finally:
        temporary.unlink(missing_ok=True)
    probe = probe_audio_file(snapshot, decode_exact=True)
    duration = float(probe["duration_seconds"])
    if duration <= 0 or duration > 30.0:
        snapshot.unlink(missing_ok=True)
        raise ValueError("sound reference audio must be longer than zero and at most 30 seconds")
    return str(snapshot), duration


def clip_source_offset_seconds(project: Project, clip: AudioClip) -> float:
    offset_ticks = int(clip.offset_ticks or 0)
    if offset_ticks <= 0:
        return 0.0
    return project.tick_duration_seconds(clip.start_ticks - offset_ticks, offset_ticks)


def clip_timeline_span_seconds(project: Project, clip: AudioClip) -> tuple[float, float]:
    start_s = project.ticks_to_seconds(clip.start_ticks)
    if clip.duration_ticks is not None:
        duration_s = project.tick_duration_seconds(clip.start_ticks, clip.duration_ticks)
    else:
        try:
            info = sf.info(str(clip.path))
            duration_s = max(0.0, info.frames / float(info.samplerate) - clip_source_offset_seconds(project, clip))
        except Exception:
            duration_s = 0.0
    return start_s, start_s + duration_s


def clip_visible_source_span_seconds(project: Project, clip: AudioClip) -> tuple[float, float]:
    """Return the source-file seconds currently exposed by one arrangement clip."""
    clip_start, clip_end = clip_timeline_span_seconds(project, clip)
    offset = clip_source_offset_seconds(project, clip)
    return offset, offset + max(0.0, clip_end - clip_start)


def job_completion_arrangement_start(project: Project, job: RenderJob) -> int:
    """Choose truthful output placement after asynchronous project drift.

    A pure arrangement move may be followed only while the clip still exposes the
    exact source-media span captured when the job was created. Trims/slips change
    that span, so generated audio must remain at the generation-time arrangement
    anchor instead of being shifted into misalignment.
    """
    original_start = int(job.arrangement_start_ticks or 0)
    if not job.clip_id:
        return original_start
    _, source_clip = find_clip(project, job.clip_id)
    if source_clip is None:
        return original_start
    if job.source_start_s is None or job.source_end_s is None:
        return int(source_clip.start_ticks)
    captured_start = float(job.source_start_s)
    captured_end = float(job.source_end_s)
    current_start, current_end = clip_visible_source_span_seconds(project, source_clip)
    tolerance_s = 0.002
    if abs(current_start - captured_start) <= tolerance_s and abs(current_end - captured_end) <= tolerance_s:
        return int(source_clip.start_ticks)
    return original_start


def inherit_extracted_stem_timing(project: Project, source_clip: AudioClip | None, generated_clip: AudioClip, source_start_s: float | None, source_end_s: float | None) -> None:
    """Rebase source tempo/beat evidence into an extracted stem without copying warp state."""
    if source_clip is None:
        return
    start = float(source_start_s) if source_start_s is not None else clip_source_offset_seconds(project, source_clip)
    if source_end_s is not None:
        end = float(source_end_s)
    else:
        end = start + project.tick_duration_seconds(source_clip.start_ticks, source_clip.duration_ticks or 0)

    def rebased(times: list[float]) -> list[float]:
        return [round(float(time) - start, 6) for time in times if start - 0.0005 <= float(time) <= end + 0.0005]

    generated_clip.analyzed_bpm = source_clip.analyzed_bpm
    beats = rebased(source_clip.beat_times or [])
    downbeats = rebased(source_clip.downbeat_times or [])
    if beats:
        generated_clip.beat_times = beats
    if downbeats:
        generated_clip.downbeat_times = downbeats
    generated_clip.warp_active = False
    generated_clip.warp_markers = []
    generated_clip.warp_source = None


def find_clip(project: Project, clip_id: str) -> tuple[Track, AudioClip] | tuple[None, None]:
    for track in project.tracks:
        for clip in track.clips:
            if clip.id == clip_id:
                return track, clip
    return None, None


def job_created_clips(project: Project, job_id: str) -> list[tuple[Track, AudioClip]]:
    """Return arrangement clips already integrated by a durable render job."""
    return [
        (track, clip)
        for track in project.tracks
        for clip in track.clips
        if clip.created_by_job_id == job_id
    ]


def resolve_vocal2bgm_source(
    project: Project,
    source_audio: str | None,
    track_id: str | None,
    clip_id: str | None,
    independent_cache_dir: Path | None = None,
    *,
    allow_any_track_audio: bool = False,
) -> tuple[str, int, float | None, float | None, str | None]:
    """Resolve Vocal2BGM / Cover input and arrangement anchoring without inventing timeline context."""
    def anchored_clip(clip: AudioClip) -> tuple[str, int, float, float, str]:
        visible_start, visible_end = clip_visible_source_span_seconds(project, clip)
        if visible_end <= visible_start:
            raise ValueError("Vocal2BGM source clip has no visible audio duration")
        return clip.path, clip.start_ticks, visible_start, visible_end, clip.id

    if track_id:
        try:
            track = project.track(track_id)
        except KeyError as exc:
            raise ValueError(f"Vocal2BGM track not found: {track_id}") from exc
        if track.type != TrackType.VOCAL:
            if not allow_any_track_audio:
                raise ValueError("Vocal2BGM track must be a vocal track")
            if clip_id:
                target_clip = next((clip for clip in track.clips if clip.id == clip_id), None)
                if target_clip is None:
                    raise ValueError(f"source clip not found on track '{track.name}': {clip_id}")
                return anchored_clip(target_clip)
            active_clips = [clip for clip in track.clips if not getattr(clip, "disabled", False)]
            if len(active_clips) == 1:
                return anchored_clip(active_clips[0])
            if len(active_clips) > 1:
                raise ValueError(f"track '{track.name}' has multiple audio clips; pass clip_id explicitly or set source_audio")
            if track.render_path:
                return track.render_path, 0, None, None, None
            raise ValueError(f"selected track '{track.name}' has no audio clips to cover")
        if independent_cache_dir is not None:
            independent_mix = build_independent_vocal_mix(project, track, independent_cache_dir)
            if independent_mix is not None:
                return str(independent_mix), 0, None, None, None
        if not track.render_path:
            raise ValueError("selected vocal track has no rendered audio; render it before Vocal2BGM")
        if not track.render_fingerprint or track.render_fingerprint != vocal_render_input_hash(project, track):
            raise ValueError("selected vocal render is stale; render the current vocal before Vocal2BGM")
        return track.render_path, 0, None, None, None

    if clip_id:
        _, clip = find_clip(project, clip_id)
        if clip is None:
            raise ValueError(f"Vocal2BGM source clip not found: {clip_id}")
        return anchored_clip(clip)

    if not source_audio:
        raise ValueError("Vocal2BGM requires a rendered vocal track, source_audio, or clip_id")
    wanted = _path_identity(source_audio)
    matches = [clip for track in project.tracks for clip in track.clips if _path_identity(clip.path) == wanted]
    if len(matches) == 1:
        return anchored_clip(matches[0])
    if len(matches) > 1:
        raise ValueError("multiple arrangement clips use this source audio; pass clip_id explicitly")
    return source_audio, 0, None, None, None


def resolve_project_audio_source(project: Project, source_audio: str | None, clip_id: str | None, operation: str) -> tuple[str, int, float | None, float | None, str | None]:
    """Resolve a project audio input clip without inventing arrangement context."""
    def anchored_clip(clip: AudioClip) -> tuple[str, int, float, float, str]:
        visible_start, visible_end = clip_visible_source_span_seconds(project, clip)
        if visible_end <= visible_start:
            raise ValueError(f"{operation} source clip has no visible audio duration")
        return clip.path, clip.start_ticks, visible_start, visible_end, clip.id

    if clip_id:
        _, clip = find_clip(project, clip_id)
        if clip is None:
            raise ValueError(f"{operation} source clip not found: {clip_id}")
        return anchored_clip(clip)
    if not source_audio:
        raise ValueError(f"{operation} requires source_audio or clip_id")
    wanted = _path_identity(source_audio)
    matches = [clip for track in project.tracks for clip in track.clips if _path_identity(clip.path) == wanted]
    if len(matches) == 1:
        return anchored_clip(matches[0])
    if len(matches) > 1:
        raise ValueError("multiple arrangement clips use this source audio; pass clip_id explicitly")
    return source_audio, 0, None, None, None


def resolve_svc_source(project: Project, source_audio: str | None, clip_id: str | None) -> tuple[str, int, float | None, float | None, str | None]:
    return resolve_project_audio_source(project, source_audio, clip_id, "SVC")


def resolve_separation_source(project: Project, source_audio: str | None, clip_id: str | None) -> tuple[str, int, float | None, float | None, str | None]:
    return resolve_project_audio_source(project, source_audio, clip_id, "stem separation")


def prepare_source_segment_input(source_audio: Path, workdir: Path, source_start_s: float | None, source_end_s: float | None) -> tuple[Path, float]:
    """Materialize the exact visible source segment and return its truthful duration."""
    if source_start_s is None and source_end_s is None:
        try:
            info = sf.info(str(source_audio))
            return source_audio, info.frames / float(info.samplerate)
        except Exception:
            data, sample_rate = read_audio(source_audio)
            if len(data) <= 0 or sample_rate <= 0:
                raise ValueError("source clip resolves to an empty audio segment") from None
            excerpt = workdir / "source_segment_excerpt.wav"
            workdir.mkdir(parents=True, exist_ok=True)
            sf.write(str(excerpt), data, sample_rate, subtype="PCM_24")
            return excerpt, len(data) / float(sample_rate)
    data, sample_rate = read_audio(source_audio)
    total = len(data) / float(sample_rate)
    start = max(0.0, float(source_start_s or 0.0))
    end = total if source_end_s is None else min(total, float(source_end_s))
    if end <= start:
        raise ValueError("source clip resolves to an empty audio segment")
    excerpt = workdir / "source_segment_excerpt.wav"
    workdir.mkdir(parents=True, exist_ok=True)
    segment = data[int(round(start * sample_rate)):int(round(end * sample_rate))]
    sf.write(str(excerpt), segment, sample_rate, subtype="PCM_24")
    return excerpt, len(segment) / float(sample_rate)


def resolve_repaint_target(project: Project, source_audio: str | None, clip_id: str | None, start_s: float, end_s: float) -> tuple[Track, AudioClip, float, float, float, float]:
    """Resolve arrangement repaint selection into source-audio seconds.

    ACE-Step expects times in the source file, while the workstation selection is in
    arrangement time. The intersection is clamped to the visible clip span and then
    shifted by the clip's source offset. Times remain seconds because clips are not
    time-stretched; piecewise tempo conversion only determines the timeline endpoints.
    """
    if not math.isfinite(float(start_s)) or not math.isfinite(float(end_s)):
        raise ValueError("repaint start_s and end_s must be finite")
    if float(start_s) < 0.0:
        raise ValueError("repaint start_s must be nonnegative")
    if end_s != -1 and end_s <= start_s:
        raise ValueError("repaint end must be greater than start")
    candidates: list[tuple[Track, AudioClip]] = []
    if clip_id:
        track, clip = find_clip(project, clip_id)
        if clip is None or track is None:
            raise ValueError(f"repaint target clip not found: {clip_id}")
        candidates.append((track, clip))
        if not source_audio:
            source_audio = clip.path
    else:
        if not source_audio:
            raise ValueError("repaint requires source_audio or clip_id")
        wanted = _path_identity(source_audio)
        for track in project.tracks:
            for clip in track.clips:
                if _path_identity(clip.path) == wanted:
                    candidates.append((track, clip))
        if not candidates:
            raise ValueError("repaint source audio must be present as an arrangement clip so timeline selection can be mapped truthfully")

    best = None
    requested_end = float("inf") if end_s == -1 else end_s
    for track, clip in candidates:
        clip_start, clip_end = clip_timeline_span_seconds(project, clip)
        overlap_start = max(float(start_s), clip_start)
        overlap_end = min(requested_end, clip_end)
        if overlap_end <= overlap_start:
            continue
        offset = clip_source_offset_seconds(project, clip)
        source_start = offset + (overlap_start - clip_start)
        source_end = offset + (overlap_end - clip_start)
        overlap = overlap_end - overlap_start
        if best is None or overlap > best[-1]:
            best = (track, clip, source_start, source_end, overlap_start, overlap_end, overlap)
    if best is None:
        raise ValueError("repaint range does not intersect the source arrangement clip")
    track, clip, source_start, source_end, overlap_start, overlap_end, _ = best
    return track, clip, source_start, source_end, overlap_start, overlap_end

ADD_LAYER_FIXED_TRACKS = {"backing_vocals", "drums", "bass", "guitar", "strings", "synth"}
ADD_LAYER_MAX_SELECTION_SECONDS = 120.0
ADD_LAYER_MAX_CONTEXT_SECONDS = 600.0


def derive_backing_reference_lyrics(project: Project, start_s: float, end_s: float) -> str:
    """Derive ordered active vocal-note lyrics overlapping an arrangement time range."""
    start_ticks = project.seconds_to_ticks(float(start_s))
    end_ticks = project.seconds_to_ticks(float(end_s))
    items: list[tuple[int, int, str]] = []
    order = 0
    for track in project.vocal_tracks():
        for note in track.active_vocal_notes():
            lyric = " ".join(str(note.lyric or "").split())
            if not lyric:
                continue
            if int(note.start_ticks) < end_ticks and int(note.end_ticks) > start_ticks:
                items.append((int(note.start_ticks), order, lyric))
            order += 1
    text = " ".join(lyric for _start, _order, lyric in sorted(items))
    if len(text) > 4096:
        raise ValueError("derived backing-vocal reference lyrics exceed the ACE-Step 4096-character lyric limit; enter a shorter reference manually")
    return text


def crop_audio_file_to_range(path: Path, start_s: float, end_s: float) -> None:
    """Crop/pad one generated audio file in place to an exact time range."""
    data, sample_rate = sf.read(str(path), always_2d=True)
    start = float(start_s)
    end = float(end_s)
    if not math.isfinite(start) or not math.isfinite(end) or end <= start or start < 0:
        raise ValueError("crop range must be finite, nonnegative, and nonempty")
    start_frame = int(round(start * sample_rate))
    target_frames = int(round((end - start) * sample_rate))
    if target_frames <= 0:
        raise ValueError("crop range resolves to an empty audio segment")
    available = max(0, len(data) - start_frame)
    source_duration = len(data) / float(sample_rate)
    if end > source_duration + 0.05:
        raise ValueError(f"generated full-context layer ended at {source_duration:.3f}s before requested crop end {end:.3f}s")
    segment = np.zeros((target_frames, data.shape[1]), dtype=data.dtype)
    copy_frames = min(target_frames, available)
    if copy_frames > 0:
        segment[:copy_frames] = data[start_frame:start_frame + copy_frames]
    sf.write(str(path), segment, sample_rate, subtype="PCM_24")


def _safe_audio_duration_ticks(
    project: Project,
    start_ticks: int,
    wav: Path,
    audio: np.ndarray,
    sample_rate: int,
) -> int:
    """Compute a guaranteed positive duration in ticks from rendered WAV media."""
    seconds = (len(audio) / float(sample_rate)) if (sample_rate and len(audio)) else 0.0
    if seconds <= 0.0 and wav.exists():
        try:
            info = sf.info(str(wav))
            if info.frames > 0 and info.samplerate > 0:
                seconds = info.frames / float(info.samplerate)
        except Exception:
            pass
    if seconds <= 0.0:
        return 1
    return max(1, int(project.seconds_to_ticks_from(start_ticks, seconds)))


MAX_PERSISTED_TERMINAL_JOBS = 200


def _prune_jobs_dict(jobs_map: dict[str, RenderJob], max_terminal: int = MAX_PERSISTED_TERMINAL_JOBS) -> tuple[dict[str, RenderJob], set[str]]:
    """Keep all non-terminal jobs plus the newest ``max_terminal`` terminal jobs."""
    active: list[RenderJob] = []
    terminal: list[RenderJob] = []
    for job in jobs_map.values():
        if job.status in _TERMINAL_JOB_STATUSES:
            terminal.append(job)
        else:
            active.append(job)
    if len(terminal) <= max_terminal:
        return dict(jobs_map), set()
    terminal.sort(key=lambda item: (float(item.finished_at or item.created_at or 0.0), float(item.created_at or 0.0), item.id))
    evicted = terminal[:-max_terminal]
    kept = active + terminal[-max_terminal:]
    return {item.id: item for item in kept}, {item.id for item in evicted}


class RenderService:
    def __init__(self, store: ProjectStore, render_root: Path, flash_client: AceMusicFlashClient | None = None):
        self.store = store
        self.render_root = Path(render_root)
        self.render_root.mkdir(parents=True, exist_ok=True)
        self.jobs_path = self.render_root / "jobs.json"
        self.instrument_engine = MidiDDSPEngine()
        self._state_lock = threading.RLock()
        self._dirty_job_ids: set[str] = set()
        self._cancel_tokens: dict[str, CancellationToken] = {}
        loaded_jobs = self._load_jobs()
        pruned_jobs, evicted_ids = _prune_jobs_dict(loaded_jobs)
        self.jobs: dict[str, RenderJob] = pruned_jobs
        if evicted_ids:
            try:
                self._persist_jobs(remove_ids=evicted_ids)
            except Exception:
                logger.warning("Failed persisting pruned job ledger on startup", exc_info=True)
        self.recovery_pending: set[str] = set()
        self._job_queue: asyncio.Queue[str | object] | None = None
        self._job_queue_loop: asyncio.AbstractEventLoop | None = None
        self._queue_worker: asyncio.Task | None = None
        self._queue_shutdown_sent = False
        self._shutdown_loop: asyncio.AbstractEventLoop | None = None
        self._enqueued_jobs: set[str] = set()
        self._diag_tasks: set[asyncio.Task] = set()
        self.flash_client = flash_client if flash_client is not None else AceMusicFlashClient()
        if hasattr(vram_manager, "register_external_vram_hint"):
            try:
                sig = inspect.signature(vram_manager.register_external_vram_hint)
                if "release_callback" in sig.parameters:
                    vram_manager.register_external_vram_hint(
                        "acemusic-flash",
                        self._flash_external_vram_hint,
                        release_callback=self._release_flash_vram,
                    )
                else:
                    vram_manager.register_external_vram_hint("acemusic-flash", self._flash_external_vram_hint)
            except (TypeError, ValueError):
                vram_manager.register_external_vram_hint("acemusic-flash", self._flash_external_vram_hint)
        self.diffsinger_library = DiffSingerLibrary(self.render_root.parent)
        self.diffsinger_engine = DiffSingerEngine(self.diffsinger_library, vram=vram_manager)
        self.catalog_installer = CatalogInstaller(self.render_root.parent, self.diffsinger_library)
        if fixture_enabled():
            self.vocal_engine = FixtureVocalEngine()
            self.music_engine = FixtureMusicEngine()
            self.speech_engine = FixtureSpeechEngine()
            self.speech_engine_name = "explicit CI speech fixture"
            self.stem_separator = None
            self.vocal_engine_name = "explicit CI synthesis fixture"
            self.music_engine_name = "explicit CI music fixture"
            self.fixture_mode = True
        else:
            self.vocal_engine = SoulXSingerEngine(vram=vram_manager)
            self.music_engine = ACEStepEngine(vram=vram_manager)
            self.speech_engine = PiperSpeechEngine(self.render_root.parent / "speech_voices")
            self.speech_engine_name = "Piper neural TTS"
            self.stem_separator = DemucsStemSeparator()
            self.vocal_engine_name = "SoulX-Singer"
            self.music_engine_name = "ACE-Step 1.5"
            self.fixture_mode = False

    @contextmanager
    def project_mutation_lock(self, project_id: str):
        """Serialize cross-thread/cross-process mutations against ``self.store``."""
        with project_mutation_lock(self.store, project_id):
            yield

    @contextmanager
    def _jobs_ledger_lock(self):
        resolved = self.jobs_path.resolve()
        lock_path = resolved.with_name(f".{resolved.name}.lock")
        with _reentrant_file_lock(f"jobs:{resolved}", lock_path):
            yield

    def _commit_project_mutation(self, project_id: str, mutator):
        """Reload latest persisted project under lock, apply surgical mutation, and save."""
        with self.project_mutation_lock(project_id):
            latest_project = self.store.get(project_id)
            result = mutator(latest_project)
            self.store.save(latest_project)
            return latest_project, result

    def _predicted_f0_path(self, project_id: str, track_id: str) -> Path:
        project_dir = self._project_dir(project_id)
        raw_tid = str(track_id or "")
        if re.fullmatch(r"[A-Za-z0-9._-]+", raw_tid) and ".." not in raw_tid:
            filename = f"predicted_f0_{raw_tid}.json"
        else:
            safe_tid = sanitize_filename_component(raw_tid, fallback="track")
            digest = hashlib.sha1(raw_tid.encode("utf-8")).hexdigest()[:8]
            filename = f"predicted_f0_{safe_tid}_{digest}.json"
        candidate = (project_dir / filename).resolve()
        if not candidate.is_relative_to(project_dir):
            raise ValueError("Invalid track id")
        return candidate

    def cancel_offline_job(self, job_id: str) -> RenderJob:
        """Atomically cancel a queued job in the durable ledger when no live server responds."""
        with self._jobs_ledger_lock():
            disk_jobs = self._read_jobs_unlocked()
            with self._state_lock:
                job = disk_jobs.get(job_id) or self.jobs.get(job_id)
            if job is None:
                raise KeyError(f"render job not found: {job_id}")
            if job.status == RenderJobStatus.RUNNING:
                raise RuntimeError(
                    "running render job is owned by another live process; cancel it through the BDF Studio server API/UI so the engine subprocess can be terminated"
                )
            if job.status != RenderJobStatus.QUEUED:
                raise ValueError(f"cannot cancel render job in status {job.status.value}")
            updated = job.model_copy(deep=True)
            updated.status = RenderJobStatus.CANCELED
            updated.progress = 0.0
            updated.message = "cancelled by user before start"
            updated.error = None
            updated.finished_at = time.time()
            disk_jobs[job_id] = updated
            jobs = sorted(disk_jobs.values(), key=lambda item: (float(item.created_at or 0.0), item.id))
            payload = json.dumps([item.model_dump(mode="json") for item in jobs], ensure_ascii=False, indent=2, allow_nan=False)
            atomic_write_text(self.jobs_path, payload)
            with self._state_lock:
                self.jobs[job_id] = updated
                self._dirty_job_ids.discard(job_id)
            token = self._cancel_tokens.get(job_id)
            if token is not None:
                token.cancel()
            return updated

    def _project_dir(self, project_id: str, base_root: Path | None = None) -> Path:
        safe_id = safe_project_id(project_id)
        root = (self.render_root if base_root is None else Path(base_root)).resolve()
        candidate = (root / safe_id).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("Invalid project id")
        return candidate

    def output_dir(self, project_id: str, job_id: str) -> Path:
        return self._project_dir(project_id) / job_id

    def snapshot_jobs(self) -> list[RenderJob]:
        """Return a thread-safe point-in-time list of tracked render jobs."""
        with self._state_lock:
            return list(self.jobs.values())

    def get_job_snapshot(self, job_id: str) -> RenderJob | None:
        """Return one render job under the shared state lock."""
        with self._state_lock:
            return self.jobs.get(job_id)

    def _use_async_diagnostics(self) -> bool:
        """Decouple heavy acoustic diagnostics from audio playback readiness in production."""
        mode = str(env_get("BDF_STUDIO_ASYNC_DIAGNOSTICS", "auto") or "auto").strip().lower()
        if mode in {"1", "true", "yes", "on"}:
            return True
        if mode in {"0", "false", "no", "off"}:
            return False
        return not self.fixture_mode

    def _record_stage_timing(self, job: RenderJob, stage: str, elapsed_ms: float) -> None:
        with self._state_lock:
            timings = dict(job.stage_timings_ms or {})
            timings[stage] = round(max(0.0, float(elapsed_ms)), 2)
            job.stage_timings_ms = timings

    def _spawn_background_diagnostic(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._diag_tasks.add(task)
        task.add_done_callback(self._diag_tasks.discard)
        return task

    async def flush_background_diagnostics(self, timeout: float = 5.0) -> None:
        """Wait briefly for post-completion diagnostic tasks before shutdown."""
        pending = [task for task in list(self._diag_tasks) if not task.done()]
        if not pending:
            return
        try:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=max(0.1, timeout))
        except (TimeoutError, asyncio.TimeoutError):
            for task in pending:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    async def _run_simple_diagnostic_bg(self, job: RenderJob, diagnostic: Path, fn) -> None:
        if self.cancellation_token(job.id).cancelled:
            return
        diag_t0 = time.perf_counter()
        try:
            await asyncio.to_thread(fn)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Background diagnostic failed for job %s: %s", job.id, exc)
            return
        job.diagnostic_path = str(diagnostic)
        self._record_stage_timing(job, "diagnostics_ms", (time.perf_counter() - diag_t0) * 1000.0)
        self._publish_job(job)

    def _flash_external_vram_hint(self) -> tuple[float, str]:
        if self.fixture_mode and not getattr(self.flash_client, "_explicit_base_url", None):
            return (0.0, "")
        try:
            base = self.flash_client.discover(force=False)
        except Exception:
            base = None
        if not base:
            return (0.0, "")
        return (4.0, f"ACE Music v1 Flash server at {base}")

    def _release_flash_vram(self) -> dict[str, object] | None:
        if self.fixture_mode and not getattr(self.flash_client, "_explicit_base_url", None):
            return None
        return self.flash_client.shutdown_service(timeout_s=8.0)

    def _read_jobs_unlocked(self) -> dict[str, RenderJob]:
        if not self.jobs_path.exists():
            return {}
        try:
            raw = json.loads(read_text_shared(self.jobs_path, encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Ignoring unreadable render job ledger %s: %s", self.jobs_path, exc)
            return {}
        if not isinstance(raw, list):
            logger.warning("Ignoring render job ledger %s because its root is not a list", self.jobs_path)
            return {}
        jobs: dict[str, RenderJob] = {}
        for index, item in enumerate(raw):
            try:
                job = RenderJob.model_validate(item)
            except (TypeError, ValidationError) as exc:
                logger.warning("Skipping invalid render job record %s in %s: %s", index, self.jobs_path, exc)
                continue
            jobs[job.id] = job
        return jobs

    def _load_jobs(self) -> dict[str, RenderJob]:
        with self._jobs_ledger_lock():
            return self._read_jobs_unlocked()

    def load_jobs_snapshot(self) -> dict[str, RenderJob]:
        """Return a fresh validated durable job-ledger snapshot without mutating live queue state."""
        return self._load_jobs()

    def _can_recover(self, job: RenderJob) -> bool:
        if job.mode == RenderMode.SVS_SCORE:
            return bool(job.project_id and job.track_id)
        if job.mode == RenderMode.VOCAL2BGM:
            return bool(job.source_audio)
        if job.mode == RenderMode.REPAINT:
            return bool(job.source_audio)
        if job.mode == RenderMode.SVC:
            return bool(job.source_audio and job.reference_voice)
        if job.mode == RenderMode.SEPARATE:
            return bool(job.source_audio)
        if job.mode in {RenderMode.COVER, RenderMode.MUSIC_ENHANCE}:
            return bool(job.source_audio) and bool(job.caption.strip()) and job.cover_strength is not None
        if job.mode == RenderMode.SOUND_GENERATE:
            return bool(job.caption.strip()) and job.duration_seconds is not None and job.arrangement_start_ticks is not None and job.start_s is not None and job.end_s is not None
        if job.mode == RenderMode.SPEECH_GENERATE:
            return bool(job.caption.strip()) and bool(job.speech_voice) and job.arrangement_start_ticks is not None
        if job.mode == RenderMode.TEXT2MUSIC:
            return bool(job.caption.strip()) and job.duration_seconds is not None and job.arrangement_start_ticks is not None
        if job.mode in {RenderMode.INSTRUMENT_LAYER, RenderMode.EXTRACT_STEM}:
            return bool(job.source_audio) and bool(job.music_track)
        if job.mode == RenderMode.ADD_LAYER:
            return bool(job.source_audio) and bool(job.music_track) and job.start_s is not None and job.end_s is not None and job.arrangement_start_ticks is not None
        if job.mode == RenderMode.INSTRUMENT_RENDER:
            return bool(job.project_id and job.track_id)
        return False

    def recover_interrupted_jobs(self) -> list[RenderJob]:
        """Requeue durable interrupted jobs whose original inputs are recoverable."""
        with self._jobs_ledger_lock():
            disk_jobs = self._read_jobs_unlocked()
            recovered: list[RenderJob] = []
            changed_ids: set[str] = set()
            with self._state_lock:
                for jid, disk_job in disk_jobs.items():
                    if jid not in self.jobs or _job_monotonic_key(disk_job) > _job_monotonic_key(self.jobs[jid]):
                        self.jobs[jid] = disk_job
                for job in self.jobs.values():
                    if job.status not in {RenderJobStatus.QUEUED, RenderJobStatus.RUNNING}:
                        continue
                    if self._can_recover(job):
                        if job.id in self.recovery_pending:
                            continue
                        changed_ids.add(job.id)
                        job.status = RenderJobStatus.QUEUED
                        job.progress = 0.0
                        job.clip_progress = {}
                        job.error = None
                        job.finished_at = None
                        job.message = "requeued after backend restart"
                        self.recovery_pending.add(job.id)
                        recovered.append(job)
                    else:
                        changed_ids.add(job.id)
                        job.status = RenderJobStatus.FAILED
                        job.error = "backend restarted before job completion and original inputs are unavailable for automatic requeue"
                        job.message = job.error
                        job.finished_at = time.time()
                    self._dirty_job_ids.add(job.id)
            if changed_ids:
                self._persist_jobs(force_ids=changed_ids)
            return recovered

    def _is_independent_mix_source(self, job: RenderJob) -> bool:
        """Whether a job input is a content-addressed independent vocal mix cache."""
        if not job.source_audio or not job.track_id:
            return False
        path = Path(job.source_audio)
        expected_dir = self.render_root / job.project_id / "vocal_independent_mixes"
        try:
            return path.name.startswith("independent-vocal-mix-") and path.parent.resolve() == expected_dir.resolve()
        except OSError:
            return False

    @staticmethod
    def _audio_file_is_readable(path: Path) -> bool:
        """Return whether a checksummed independent-mix cache remains intact."""
        return audio_cache_file_valid(path)

    def _restore_independent_mix_source(self, job: RenderJob) -> None:
        """Rebuild a missing/corrupt independent mix only if the exact cache identity is unchanged."""
        if not self._is_independent_mix_source(job):
            return
        original = Path(job.source_audio or "")
        if original.exists() and self._audio_file_is_readable(original):
            return
        try:
            project = self.store.get(job.project_id)
            track = project.track(job.track_id or "")
        except KeyError as exc:
            raise ValueError("independent vocal mix cache is missing/corrupt and its source project or track no longer exists") from exc
        try:
            rebuilt = build_independent_vocal_mix(project, track, self.render_root / job.project_id / "vocal_independent_mixes")
        except Exception as exc:
            raise ValueError(f"independent vocal mix cache is missing/corrupt and cannot be rebuilt: {exc}") from exc
        if rebuilt is None or rebuilt.name != original.name or rebuilt.parent.resolve() != original.parent.resolve():
            raise ValueError("independent vocal mix cache is missing/corrupt and current clip inputs cannot rebuild the original job input unchanged; recreate the generation job")
        if not self._audio_file_is_readable(rebuilt):
            raise ValueError("rebuilt independent vocal mix cache is unreadable")
        job.source_audio = str(rebuilt)

    async def _recover_and_run_music_generation(self, job: RenderJob) -> RenderJob:
        await asyncio.to_thread(self._restore_independent_mix_source, job)
        return await self.run_music_generation(
            job.id,
            job.source_audio,
            job.caption,
            job.start_s if job.start_s is not None else 0.0,
            job.end_s if job.end_s is not None else -1.0,
        )

    def recovery_coro(self, job: RenderJob):
        if job.mode == RenderMode.SVS_SCORE:
            return self.run_vocal_render(job.id)
        if job.mode in {RenderMode.VOCAL2BGM, RenderMode.REPAINT, RenderMode.TEXT2MUSIC, RenderMode.INSTRUMENT_LAYER, RenderMode.ADD_LAYER, RenderMode.EXTRACT_STEM, RenderMode.COVER, RenderMode.MUSIC_ENHANCE, RenderMode.SOUND_GENERATE, RenderMode.SPEECH_GENERATE}:
            return self._recover_and_run_music_generation(job)
        if job.mode == RenderMode.SVC:
            return self.run_svc(job.id, job.source_audio or "", job.reference_voice or "")
        if job.mode == RenderMode.SEPARATE:
            return self.run_separation(job.id, job.source_audio or "")
        if job.mode == RenderMode.INSTRUMENT_RENDER:
            return self.run_instrument_render(job.id)
        raise ValueError(f"unsupported render job mode for recovery: {job.mode}")

    def _persist_jobs(self, force_ids: set[str] | None = None, remove_ids: set[str] | None = None) -> None:
        # Hold the cross-process ledger lock across load+merge+atomic_write so concurrent
        # RenderService instances/threads never drop sibling jobs or overwrite newer status.
        forced = force_ids or set()
        removed = set(remove_ids or ())
        with self._jobs_ledger_lock():
            disk_jobs = self._read_jobs_unlocked()
            for jid in removed:
                disk_jobs.pop(jid, None)
            with self._state_lock:
                for jid in removed:
                    self.jobs.pop(jid, None)
                    self._dirty_job_ids.discard(jid)
                    self._cancel_tokens.pop(jid, None)
                merged: dict[str, RenderJob] = dict(disk_jobs)
                for mem_job in list(self.jobs.values()):
                    jid = mem_job.id
                    if jid in forced or jid not in merged:
                        chosen = mem_job.model_copy(deep=True)
                    else:
                        disk_job = merged[jid]
                        mem_key = _job_monotonic_key(mem_job)
                        disk_key = _job_monotonic_key(disk_job)
                        if mem_key > disk_key or jid in self._dirty_job_ids or mem_key == disk_key:
                            chosen = mem_job.model_copy(deep=True)
                        else:
                            chosen = disk_job
                            _sync_job_fields(mem_job, disk_job)
                    merged[jid] = chosen
                merged, evicted_terminal = _prune_jobs_dict(merged)
                for jid in evicted_terminal:
                    self.jobs.pop(jid, None)
                    self._dirty_job_ids.discard(jid)
                    self._cancel_tokens.pop(jid, None)
                persisted_dirty_keys = {
                    jid: _job_monotonic_key(self.jobs[jid])
                    for jid in list(self._dirty_job_ids)
                    if jid in self.jobs
                }
                jobs = sorted(merged.values(), key=lambda item: (float(item.created_at or 0.0), item.id))
            payload = json.dumps([job.model_dump(mode="json") for job in jobs], ensure_ascii=False, indent=2, allow_nan=False)
            atomic_write_text(self.jobs_path, payload)
            with self._state_lock:
                for jid, snap_key in persisted_dirty_keys.items():
                    current = self.jobs.get(jid)
                    if current is None or _job_monotonic_key(current) == snap_key:
                        self._dirty_job_ids.discard(jid)

    def cleanup_stale_render_artifacts(self, *, max_age_seconds: float = 7 * 86400.0) -> dict[str, int]:
        """Remove unreferenced stale render cache files/directories safely without touching active outputs."""
        now = time.time()
        referenced: set[Path] = set()
        with self._state_lock:
            for job in self.jobs.values():
                for candidate in (job.output_path, job.source_audio, job.diagnostic_path, job.acoustic_metrics_path, job.predicted_f0_path):
                    if candidate:
                        try:
                            referenced.add(Path(candidate).resolve(strict=False))
                        except OSError:
                            pass
        for summary in self.store.list():
            if summary.get("corrupt"):
                continue
            try:
                proj = self.store.get(summary["id"])
            except Exception:
                continue
            for track in proj.tracks:
                if track.render_path:
                    referenced.add(Path(track.render_path).resolve(strict=False))
                if track.frozen and track.frozen.audio_path:
                    referenced.add(Path(track.frozen.audio_path).resolve(strict=False))
                for clip in track.clips:
                    if clip.path:
                        referenced.add(Path(clip.path).resolve(strict=False))
                for vclip in track.vocal_clips or []:
                    if vclip.render_path:
                        referenced.add(Path(vclip.render_path).resolve(strict=False))

        removed_files = 0
        removed_dirs = 0
        cache_subdirs = ("vocal_clip_cache", "vocal_independent_mixes", "add_layer_inputs", "music_enhance_inputs")
        for proj_dir in list(self.render_root.iterdir()):
            if not proj_dir.is_dir() or proj_dir.is_symlink():
                continue
            for sub in cache_subdirs:
                cache_dir = proj_dir / sub
                if not cache_dir.is_dir() or cache_dir.is_symlink():
                    continue
                for item in list(cache_dir.iterdir()):
                    if item.is_symlink():
                        continue
                    try:
                        resolved = item.resolve(strict=False)
                        if resolved in referenced:
                            continue
                        if max_age_seconds > 0.0 and (now - item.stat().st_mtime) < max_age_seconds:
                            continue
                        if item.is_file():
                            item.unlink(missing_ok=True)
                            removed_files += 1
                        elif item.is_dir():
                            shutil.rmtree(item, ignore_errors=True)
                            removed_dirs += 1
                    except OSError:
                        continue
        return {"removed_files": removed_files, "removed_dirs": removed_dirs}

    def _publish_job(self, job: RenderJob) -> None:
        with self._state_lock:
            live = self.jobs.get(job.id)
            if live is None:
                self.jobs[job.id] = job
            elif live is not job and _job_monotonic_key(job) >= _job_monotonic_key(live):
                _sync_job_fields(live, job)
            self._dirty_job_ids.add(job.id)
            if job.status in _TERMINAL_JOB_STATUSES:
                self._cancel_tokens.pop(job.id, None)
        self._persist_jobs()
        event_bus.publish("render_job", job.model_dump(mode="json"))
        if job.status == RenderJobStatus.COMPLETED and job.output_path:
            callback = getattr(self, "completed_render_output_callback", None)
            if callable(callback):
                try:
                    callback(job)
                except Exception:
                    # Handoff mirroring is strictly best-effort: a sync-directory
                    # failure must never alter or invalidate the completed render.
                    pass

    def _publish_project(self, project: Project) -> None:
        event_bus.publish(
            "project_updated",
            {"project_id": project.id, "project": project.model_dump(mode="json")},
        )

    def _report_job_progress(self, job_id: str, progress: float, message: str) -> None:
        with self._state_lock:
            job = self.jobs.get(job_id)
            if job is None or job.status != RenderJobStatus.RUNNING or self.cancellation_token(job_id).cancelled:
                return
            job.progress = max(job.progress, min(0.95, progress))
            job.message = message
            self._dirty_job_ids.add(job_id)
        self._publish_job(job)

    def _report_job_clip_progress(self, job_id: str, clip_id: str, clip_progress: float, progress: float, message: str) -> None:
        with self._state_lock:
            job = self.jobs.get(job_id)
            if job is None or job.status != RenderJobStatus.RUNNING or self.cancellation_token(job_id).cancelled:
                return
            job.clip_progress[clip_id] = max(job.clip_progress.get(clip_id, 0.0), min(1.0, max(0.0, clip_progress)))
            job.progress = max(job.progress, min(0.95, progress))
            job.message = message
            self._dirty_job_ids.add(job_id)
        self._publish_job(job)

    def _progress_callback(self, job_id: str):
        loop = asyncio.get_running_loop()

        def report(progress: float, message: str) -> None:
            loop.call_soon_threadsafe(self._report_job_progress, job_id, progress, message)

        return report

    def _clip_progress_callback(self, job_id: str, clip_id: str, base_progress: float, progress_span: float, label: str):
        loop = asyncio.get_running_loop()

        def report(progress: float, message: str) -> None:
            bounded = max(0.0, min(1.0, progress))
            loop.call_soon_threadsafe(
                self._report_job_clip_progress,
                job_id,
                clip_id,
                bounded,
                base_progress + bounded * progress_span,
                f"{label}: {message}",
            )

        return report

    def cancellation_token(self, job_id: str) -> CancellationToken:
        with self._state_lock:
            token = self._cancel_tokens.get(job_id)
            if token is None:
                token = CancellationToken()
                self._cancel_tokens[job_id] = token
            return token

    def raise_if_cancelled(self, job_id: str) -> None:
        if self.cancellation_token(job_id).cancelled:
            raise JobCancelled("render job cancelled")

    def cancel_job(self, job_id: str) -> RenderJob:
        with self._state_lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(f"render job not found: {job_id}")
            if job.status == RenderJobStatus.QUEUED:
                job.status = RenderJobStatus.CANCELED
                job.progress = 0.0
                job.message = "cancelled before engine start"
                job.error = None
                job.finished_at = time.time()
                self._dirty_job_ids.add(job_id)
                token = self.cancellation_token(job_id)
            elif job.status == RenderJobStatus.RUNNING:
                job.message = "cancellation requested; terminating engine process"
                self._dirty_job_ids.add(job_id)
                token = self.cancellation_token(job_id)
            else:
                raise ValueError(f"cannot cancel render job in state {job.status}")
        token.cancel()
        self._publish_job(job)
        return job

    def _claim_queued_job(self, job_id: str) -> RenderJob | None:
        """Atomically move a queued job into RUNNING before execution starts.

        Cancellation endpoints run in FastAPI's threadpool while the FIFO worker runs on
        the event loop. Claiming under the same lock as cancellation closes the tiny
        window where a job could be marked canceled and then overwrite itself back to
        running.
        """
        with self._state_lock:
            job = self.jobs.get(job_id)
            if job is None or job.status != RenderJobStatus.QUEUED:
                return None
            job.status = RenderJobStatus.RUNNING
            self._dirty_job_ids.add(job_id)
            return job

    def _record_job_exception(self, job: RenderJob, exc: Exception) -> None:
        with self._state_lock:
            if isinstance(exc, JobCancelled) or self.cancellation_token(job.id).cancelled:
                job.status = RenderJobStatus.CANCELED
                job.error = None
                job.message = "cancelled"
            else:
                sanitized = _redact_string_paths(str(exc))
                job.status = RenderJobStatus.FAILED
                job.error = sanitized
                job.message = sanitized
            job.finished_at = time.time()
            self._dirty_job_ids.add(job.id)

    def _cancel_job_on_task_cancel(self, job: RenderJob) -> None:
        """Transition an awaited render job cleanly to CANCELED when its task is cancelled."""
        self.cancellation_token(job.id).cancel()
        with self._state_lock:
            if job.status not in _TERMINAL_JOB_STATUSES:
                job.status = RenderJobStatus.CANCELED
                job.error = None
                job.message = "cancelled"
                job.finished_at = time.time()
                self._dirty_job_ids.add(job.id)
        self._publish_job(job)
        event_bus.publish("project_updated", {"project_id": job.project_id})

    def enqueue_job(self, job_id: str) -> None:
        """Serialize server-triggered jobs so heavy engines never contend for VRAM."""
        loop = asyncio.get_running_loop()
        if self._queue_shutdown_sent:
            if self._shutdown_loop is None or (not self._shutdown_loop.is_closed()) or self._shutdown_loop is loop:
                raise RuntimeError("render service is shutting down and cannot enqueue new jobs")
            self._queue_shutdown_sent = False
            self._shutdown_loop = None
        if job_id not in self.jobs:
            raise KeyError(f"render job not found: {job_id}")
        if job_id in self._enqueued_jobs:
            return
        if self._job_queue is None or self._job_queue_loop is not loop:
            self._job_queue = asyncio.Queue(maxsize=256)
            self._job_queue_loop = loop
            self._queue_worker = None
            self._queue_shutdown_sent = False
        self._enqueued_jobs.add(job_id)
        try:
            self._job_queue.put_nowait(job_id)
        except asyncio.QueueFull as exc:
            self._enqueued_jobs.discard(job_id)
            raise RuntimeError("render job queue is full (256 pending jobs); wait for active jobs to finish or cancel queued jobs") from exc
        if self._queue_worker is None or self._queue_worker.done():
            self._queue_worker = loop.create_task(self._drain_job_queue())

    async def _drain_job_queue(self) -> None:
        # Background render tasks must never inherit an HTTP caller's async lock token.
        _ASYNC_LOCK_OWNER.set(None)
        assert self._job_queue is not None
        while True:
            job_id = await self._job_queue.get()
            try:
                if not isinstance(job_id, str):
                    return
                self._enqueued_jobs.discard(job_id)
                try:
                    job = self._claim_queued_job(job_id)
                    if job is not None:
                        await self.recovery_coro(job)
                except asyncio.CancelledError:
                    job = self.jobs.get(job_id)
                    if job is not None:
                        self._cancel_job_on_task_cancel(job)
                    raise
                except Exception as exc:
                    job = self.jobs.get(job_id)
                    if job is not None:
                        with self._state_lock:
                            already_terminal = job.status in _TERMINAL_JOB_STATUSES
                        if not already_terminal:
                            self._record_job_exception(job, exc)
                            self._publish_job(job)
            finally:
                self._job_queue.task_done()

    def _cancel_active_jobs_for_shutdown(self) -> None:
        changed: list[RenderJob] = []
        with self._state_lock:
            for job in self.jobs.values():
                if job.status == RenderJobStatus.QUEUED:
                    job.status = RenderJobStatus.CANCELED
                    job.progress = 0.0
                    job.message = "cancelled during server shutdown"
                    job.error = None
                    job.finished_at = time.time()
                elif job.status == RenderJobStatus.RUNNING:
                    job.message = "server shutdown requested; terminating engine process"
                else:
                    continue
                self._dirty_job_ids.add(job.id)
                token = self._cancel_tokens.get(job.id)
                if token is None:
                    token = CancellationToken()
                    self._cancel_tokens[job.id] = token
                token.cancel()
                changed.append(job)
        for job in changed:
            self._publish_job(job)

    async def shutdown(self, grace_timeout: float = 5.0) -> None:
        """Stop accepting work, cancel engine tokens, then give the FIFO worker a bounded grace period.

        Cancellation is cooperative because heavy engines often run in worker threads or child
        processes. The sentinel lets the queue worker finish cancellation cleanup and exit;
        only a worker that still ignores cancellation after the grace period is task-cancelled.
        """
        self._cancel_active_jobs_for_shutdown()
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        self._shutdown_loop = self._job_queue_loop or running_loop
        if self._job_queue is not None and not self._queue_shutdown_sent:
            try:
                self._job_queue.put_nowait(object())
            except asyncio.QueueFull:
                pass
        self._queue_shutdown_sent = True
        if self._queue_worker is not None and not self._queue_worker.done():
            try:
                await asyncio.wait_for(self._queue_worker, timeout=max(0.1, grace_timeout))
            except (TimeoutError, asyncio.TimeoutError):
                self._queue_worker.cancel()
                try:
                    await self._queue_worker
                except asyncio.CancelledError:
                    pass
            except asyncio.CancelledError:
                raise
        await self.flush_background_diagnostics(timeout=min(2.0, grace_timeout))
        if hasattr(self, "vocal_engine") and hasattr(self.vocal_engine, "shutdown"):
            self.vocal_engine.shutdown()
        if hasattr(self, "music_engine") and hasattr(self.music_engine, "shutdown"):
            self.music_engine.shutdown()
        if hasattr(self, "diffsinger_engine") and hasattr(self.diffsinger_engine, "shutdown"):
            self.diffsinger_engine.shutdown()
        lock = getattr(vram_manager, "_lock", None)
        hints = getattr(vram_manager, "_external_vram_hints", None)
        if lock is not None and isinstance(hints, dict):
            with lock:
                if hints.get("acemusic-flash") == self._flash_external_vram_hint:
                    hints.pop("acemusic-flash", None)
                    rel = getattr(vram_manager, "_external_vram_release_hooks", None)
                    if isinstance(rel, dict):
                        rel.pop("acemusic-flash", None)

    def create_add_layer_candidate_jobs(
        self,
        project_id: str,
        layer_type: str,
        caption: str,
        start_s: float,
        end_s: float,
        use_full_project_context: bool = False,
        candidate_count: int = 1,
        lyrics: str = "",
        custom_instrument: str = "",
    ) -> list[RenderJob]:
        """Render one immutable project-context input and create durable unplaced candidate jobs."""
        project = self.store.get(project_id)
        layer = str(layer_type or "").strip().lower()
        if layer == "custom":
            normalized_custom = normalize_custom_instrument_text(custom_instrument)
        else:
            if str(custom_instrument or "").strip():
                raise ValueError("custom instrument text applies only to the Custom Add a Layer type")
            normalized_custom = ""
        if layer != "custom":
            normalized_layer = normalize_instrument_track_name(layer)
            if normalized_layer not in ADD_LAYER_FIXED_TRACKS:
                raise ValueError("Add a Layer supports backing_vocals, drums, bass, guitar, strings, synth, or custom in this workflow")
            layer = normalized_layer
        if start_s is None or end_s is None or not math.isfinite(float(start_s)) or not math.isfinite(float(end_s)):
            raise ValueError("Add a Layer requires a finite arrangement time selection")
        if float(start_s) < 0:
            raise ValueError("Add a Layer selection start must be nonnegative")
        if float(end_s) <= float(start_s):
            raise ValueError("Add a Layer selection end must be greater than its start")
        selection_seconds = float(end_s) - float(start_s)
        if not 1.0 <= selection_seconds <= ADD_LAYER_MAX_SELECTION_SECONDS:
            raise ValueError("Add a Layer selection length must be between 1 and 120 seconds")
        if use_full_project_context and float(end_s) > ADD_LAYER_MAX_CONTEXT_SECONDS + 0.000001:
            raise ValueError("full-project context exceeds the ACE-Step 600-second source limit")
        candidate_count = int(candidate_count)
        if not 1 <= candidate_count <= 4:
            raise ValueError("Add a Layer candidate count must be between 1 and 4")
        style_caption = str(caption or "").strip()
        if not style_caption:
            raise ValueError("Add a Layer requires a non-empty style caption")
        if len(style_caption) > 512:
            raise ValueError("Add a Layer style caption must be at most 512 characters")
        if normalized_custom and len(normalized_custom + ", " + style_caption) > 512:
            raise ValueError("combined custom-instrument/style caption must be at most 512 characters")
        reference_lyrics = str(lyrics or "")
        if len(reference_lyrics) > 4096:
            raise ValueError("Add a Layer backing reference lyrics must be at most 4096 characters")
        if layer != "backing_vocals" and reference_lyrics.strip():
            raise ValueError("backing reference lyrics apply only to the Backing Vocals layer type")
        if layer == "backing_vocals" and not reference_lyrics.strip():
            reference_lyrics = derive_backing_reference_lyrics(project, float(start_s), float(end_s))
            if not reference_lyrics.strip():
                raise ValueError("backing-vocal layer generation requires reference lyrics; no active vocal lyrics overlap the selection")

        group_id = new_id("layergroup")
        context_dir = self._project_dir(project_id) / "add_layer_inputs"
        context_path = context_dir / f"{group_id}-context.wav"
        jobs: list[RenderJob] = []
        try:
            if use_full_project_context:
                render_master_context_input(project, context_path, minimum_duration_seconds=float(end_s))
            else:
                start_ticks = project.seconds_to_ticks(float(start_s))
                end_ticks = project.seconds_to_ticks(float(end_s))
                render_master_range_input(project, context_path, start_ticks, end_ticks)
            info = sf.info(str(context_path))
            context_duration = info.frames / float(info.samplerate)
            if use_full_project_context and context_duration > ADD_LAYER_MAX_CONTEXT_SECONDS + 0.000001:
                raise ValueError("full-project context exceeds the ACE-Step 600-second source limit")

            for index in range(1, candidate_count + 1):
                jobs.append(
                    self.create_job(
                        project_id,
                        RenderMode.ADD_LAYER,
                        source_audio=str(context_path),
                        caption=style_caption,
                        lyrics=reference_lyrics,
                        start_s=float(start_s),
                        end_s=float(end_s),
                        music_track=layer,
                        custom_instrument=normalized_custom,
                        use_full_project_context=bool(use_full_project_context),
                        candidate_group_id=group_id,
                        candidate_index=index,
                    )
                )
            return jobs
        except BaseException:
            if jobs:
                rollback_ids = {job.id for job in jobs}
                with self._state_lock:
                    for jid in rollback_ids:
                        self.jobs.pop(jid, None)
                        self._dirty_job_ids.discard(jid)
                        self._cancel_tokens.pop(jid, None)
                try:
                    self._persist_jobs(remove_ids=rollback_ids)
                except Exception:
                    logger.warning("Failed persisting rollback of Add-a-Layer candidates %s", sorted(rollback_ids), exc_info=True)
            context_path.unlink(missing_ok=True)
            raise

    async def create_add_layer_candidate_jobs_async(self, *args, **kwargs) -> list[RenderJob]:
        """Create candidate jobs without blocking the FastAPI event loop on master-mix rendering."""
        return await asyncio.to_thread(self.create_add_layer_candidate_jobs, *args, **kwargs)

    def commit_add_layer_candidate(self, job_id: str) -> dict[str, object]:
        """Explicitly adopt one completed unplaced Add a Layer candidate into the arrangement."""
        job = self.get_job_snapshot(job_id)
        if job is None:
            raise KeyError(f"render job not found: {job_id}")
        if job.mode != RenderMode.ADD_LAYER:
            raise ValueError("only Add a Layer candidate jobs can be committed through this endpoint")
        if job.status != RenderJobStatus.COMPLETED or not job.output_path:
            raise ValueError("Add a Layer candidate must complete before it can be committed")
        output = Path(job.output_path)
        if not output.exists():
            raise ValueError("Add a Layer candidate output file is missing")
        try:
            info = sf.info(str(output))
        except Exception as exc:
            raise ValueError(f"Add a Layer candidate output is not a readable audio file: {exc}") from exc
        if info.frames <= 0 or info.samplerate <= 0:
            raise ValueError("Add a Layer candidate output is empty or invalid")
        arrangement_start_ticks = job.arrangement_start_ticks
        if arrangement_start_ticks is None or int(arrangement_start_ticks) < 0:
            raise ValueError("Add a Layer candidate is missing its exact arrangement placement")
        generated_seconds = info.frames / float(info.samplerate)
        snapshot = self.store.get(job.project_id)
        pre_duration_ticks = snapshot.seconds_to_ticks_from(int(arrangement_start_ticks), generated_seconds)
        layer_name = job.custom_instrument if job.music_track == "custom" else job.music_track.replace("_", " ").title()
        pre_clip = AudioClip(
            path=str(output),
            start_ticks=int(arrangement_start_ticks),
            duration_ticks=pre_duration_ticks,
            label=f"{layer_name} layer",
            created_by_job_id=job.id,
        )
        auto_analyze_clip_on_placement(snapshot, pre_clip)

        with self.project_mutation_lock(job.project_id):
            project = self.store.get(job.project_id)
            existing_track = None
            existing_clip = None
            for candidate_track in project.tracks:
                for candidate_clip in candidate_track.clips:
                    if candidate_clip.created_by_job_id == job.id:
                        existing_track = candidate_track
                        existing_clip = candidate_clip
                        break
                if existing_track is not None:
                    break
            if existing_track is not None and existing_clip is not None:
                already_committed = True
                result_track, result_clip = existing_track, existing_clip
            else:
                already_committed = False
                duration_ticks = project.seconds_to_ticks_from(int(arrangement_start_ticks), generated_seconds)
                result_track = project.add_track(
                    Track(name=f"ACE-Step {layer_name}", type=TrackType.ACCOMPANIMENT, color="#3a9bdc", created_by_job_id=job.id)
                )
                result_clip = pre_clip.model_copy(update={"duration_ticks": duration_ticks})
                result_track.clips.append(result_clip)
                result_track.render_path = str(output)
                result_track.render_revision += 1
                self.store.save(project)

        with self._state_lock:
            job.add_layer_adopted_clip_id = result_clip.id
            job.message = "completed; candidate already committed to arrangement" if already_committed else "completed; candidate committed to arrangement"
            self._dirty_job_ids.add(job.id)
        if not already_committed:
            self._publish_project(project)
        self._publish_job(job)
        return {"job": job, "track": result_track, "clip": result_clip, "project": project, "already_committed": already_committed}

    def commit_enhancement(self, job_id: str, placement: str = "new_track") -> dict[str, object]:
        """Explicitly place one completed uncommitted enhancement version into the arrangement.

        `new_track` is the non-destructive default: one fresh audio track plus the
        enhanced clip at the exact selection start. `replace` first re-validates the
        generation-time contributing-source snapshot against the current arrangement
        and atomically deletes exactly those in-range contributors before placing the
        enhanced mixture clip; any drift, video audio, frozen tracks, or looped chord
        intersections reject loudly without mutation.
        """
        job = self.get_job_snapshot(job_id)
        if job is None:
            raise KeyError(f"render job not found: {job_id}")
        if job.mode != RenderMode.MUSIC_ENHANCE:
            raise ValueError("only music-enhancement jobs can be committed through this endpoint")
        if placement not in {"new_track", "replace"}:
            raise ValueError("enhancement placement must be new_track or replace")
        if job.status != RenderJobStatus.COMPLETED or not job.output_path:
            raise ValueError("enhancement must complete before it can be placed")
        output = Path(job.output_path)
        if not output.exists():
            raise ValueError("enhancement output file is missing")
        try:
            info = sf.info(str(output))
        except Exception as exc:
            raise ValueError(f"enhancement output is not a readable audio file: {exc}") from exc
        if info.frames <= 0 or info.samplerate <= 0:
            raise ValueError("enhancement output is empty or invalid")
        arrangement_start_ticks = job.arrangement_start_ticks
        if arrangement_start_ticks is None or int(arrangement_start_ticks) < 0:
            raise ValueError("enhancement is missing its exact arrangement placement")
        generated_seconds = info.frames / float(info.samplerate)
        snapshot = self.store.get(job.project_id)
        pre_duration_ticks = snapshot.seconds_to_ticks_from(int(arrangement_start_ticks), generated_seconds)
        pre_clip = AudioClip(
            path=str(output),
            start_ticks=int(arrangement_start_ticks),
            duration_ticks=pre_duration_ticks,
            label="Enhanced selection",
            created_by_job_id=job.id,
        )
        auto_analyze_clip_on_placement(snapshot, pre_clip)

        replacement_counts = None
        with self.project_mutation_lock(job.project_id):
            project = self.store.get(job.project_id)
            existing_track = None
            existing_clip = None
            for candidate_track in project.tracks:
                for candidate_clip in candidate_track.clips:
                    if candidate_clip.created_by_job_id == job.id:
                        existing_track = candidate_track
                        existing_clip = candidate_clip
                        break
                if existing_track is not None:
                    break
            if existing_track is not None and existing_clip is not None:
                previous = str(job.enhance_placement or "")
                if previous and previous != placement:
                    label = "a comparison track" if previous == "new_track" else "an in-place replacement"
                    raise ValueError(f"this enhancement is already placed as {label}; undo that placement before placing it differently")
                already_committed = True
                result_track, result_clip = existing_track, existing_clip
            else:
                already_committed = False
                if placement == "replace":
                    validate_replacement_snapshot(project, dict(job.enhance_source_snapshot or {}))
                duration_ticks = project.seconds_to_ticks_from(int(arrangement_start_ticks), generated_seconds)
                if placement == "replace":
                    replacement_counts = apply_enhancement_replacement(project, dict(job.enhance_source_snapshot or {}))
                result_track = project.add_track(
                    Track(name="Music Enhancer", type=TrackType.AUDIO, color="#d88cff", created_by_job_id=job.id)
                )
                result_clip = pre_clip.model_copy(update={"duration_ticks": duration_ticks})
                result_track.clips.append(result_clip)
                result_track.render_path = str(output)
                result_track.render_revision += 1
                self.store.save(project)

        with self._state_lock:
            job.enhance_adopted_clip_id = result_clip.id
            if not already_committed:
                job.enhance_placement = placement
            job.message = (
                "completed; enhancement already placed in arrangement"
                if already_committed
                else ("completed; enhancement replaced selection" if placement == "replace" else "completed; enhancement placed on comparison track")
            )
            self._dirty_job_ids.add(job.id)
        if not already_committed:
            self._publish_project(project)
        self._publish_job(job)
        result: dict[str, object] = {"job": job, "track": result_track, "clip": result_clip, "project": project, "already_committed": already_committed}
        if replacement_counts is not None:
            result["replacement"] = replacement_counts
        return result

    def create_job(
        self,
        project_id: str,
        mode: RenderMode,
        track_id: str | None = None,
        source_audio: str | None = None,
        reference_voice: str | None = None,
        caption: str = "",
        lyrics: str = "",
        start_s: float | None = None,
        end_s: float | None = None,
        clip_id: str | None = None,
        pitch_shift: int = 0,
        auto_shift: bool = False,
        duration_seconds: float | None = None,
        arrangement_start_ticks: int | None = None,
        music_track_classes: list[str] | None = None,
        music_track: str | None = None,
        cover_strength: float | None = None,
        repaint_strength: float | None = None,
        sound_pitch_shift: float = 0.0,
        sound_loudness: float = 1.0,
        speech_rows: list[dict] | None = None,
        speech_voice: str = "",
        speech_speed: float = 1.0,
        speech_pitch: float = 0.0,
        speech_loudness: float = 1.0,
        custom_instrument: str = "",
        use_full_project_context: bool = False,
        candidate_group_id: str = "",
        candidate_index: int = 0,
        enhance_key: str = "",
        enhance_key_confidence: float = 0.0,
        enhance_key_source: str = "",
        enhance_bpm: int = 0,
        enhance_source_snapshot: dict | None = None,
        sound_loop_ready: bool = False,
        sound_loop_crossfade_ms: float = 0.0,
        music_backend: str = "auto",
        auto_extract_vocal_midi: bool = False,
    ) -> RenderJob:
        if mode in {RenderMode.SVS_SCORE, RenderMode.INSTRUMENT_RENDER} and track_id:
            from bdf_studio.core.freeze import FrozenTrackLockError

            check_project = self.store.get(project_id)
            check_track = check_project.track(track_id)
            if check_track.frozen is not None:
                raise FrozenTrackLockError(f"track '{check_track.name}' is frozen; unfreeze it before rendering")
        if mode == RenderMode.SVS_MELODY:
            raise ValueError("svs_melody render mode is not supported; use svs_score or svc")
        if music_backend not in {"auto", "acestep", "flash"}:
            raise ValueError("music_backend must be auto, acestep, or flash")
        if music_backend != "auto" and mode not in {RenderMode.TEXT2MUSIC, RenderMode.COVER, RenderMode.MUSIC_ENHANCE}:
            raise ValueError("music_backend applies only to text2music, cover, or music-enhance jobs")
        if auto_extract_vocal_midi and mode != RenderMode.SEPARATE:
            raise ValueError("auto_extract_vocal_midi applies only to stem-separation jobs")
        source_start_s = None
        source_end_s = None
        for timing_value in (start_s, end_s, duration_seconds):
            if timing_value is not None and not math.isfinite(float(timing_value)):
                raise ValueError("render timing parameters must be finite")
        requested_arrangement_start_ticks = arrangement_start_ticks
        arrangement_start_ticks = None
        pitch_shift = int(pitch_shift)
        sound_pitch_shift = float(sound_pitch_shift)
        sound_loudness = float(sound_loudness)
        if mode != RenderMode.SOUND_GENERATE and (sound_pitch_shift != 0.0 or sound_loudness != 1.0):
            raise ValueError("sound_pitch_shift/sound_loudness apply only to sound-generation jobs")
        sound_loop_beats = 0
        if mode != RenderMode.SOUND_GENERATE and (sound_loop_ready or sound_loop_crossfade_ms):
            raise ValueError("loop-ready mode applies only to sound-generation jobs")
        if mode == RenderMode.SOUND_GENERATE:
            if not math.isfinite(sound_pitch_shift) or not -12.0 <= sound_pitch_shift <= 12.0:
                raise ValueError("sound-generation pitch shift must be between -12 and +12 semitones")
            if not math.isfinite(sound_loudness) or not 0.5 <= sound_loudness <= 2.0:
                raise ValueError("sound-generation loudness must be between x0.5 and x2")
        speech_speed = float(speech_speed)
        speech_pitch = float(speech_pitch)
        speech_loudness = float(speech_loudness)
        if mode != RenderMode.SPEECH_GENERATE and (speech_voice or speech_speed != 1.0 or speech_pitch != 0.0 or speech_loudness != 1.0):
            raise ValueError("speech voice/speed/pitch/loudness apply only to speech-generation jobs")
        if mode != RenderMode.ADD_LAYER and (custom_instrument or use_full_project_context or candidate_group_id or candidate_index):
            raise ValueError("custom instrument/full-context/candidate metadata apply only to Add a Layer jobs")
        if mode != RenderMode.MUSIC_ENHANCE and (enhance_key or enhance_key_source or enhance_bpm or enhance_source_snapshot):
            raise ValueError("enhancement key/BPM/snapshot metadata apply only to music-enhancement jobs")
        if mode == RenderMode.SPEECH_GENERATE:
            if not math.isfinite(speech_speed) or not 0.5 <= speech_speed <= 2.0:
                raise ValueError("speech-generation speed must be between x0.5 and x2")
            if not math.isfinite(speech_pitch) or not -12.0 <= speech_pitch <= 12.0:
                raise ValueError("speech-generation pitch must be between -12 and +12 semitones")
            if not math.isfinite(speech_loudness) or not 0.5 <= speech_loudness <= 2.0:
                raise ValueError("speech-generation loudness must be between x0.5 and x2")
        if mode != RenderMode.SVC and (pitch_shift != 0 or auto_shift):
            raise ValueError("pitch_shift/auto_shift apply only to SVC conversion jobs")
        if pitch_shift < -24 or pitch_shift > 24:
            raise ValueError("SVC pitch_shift must be between -24 and +24 semitones")
        if auto_shift and pitch_shift != 0:
            raise ValueError("choose either automatic SVC key matching or a nonzero manual pitch shift, not both")
        if cover_strength is not None and mode not in {RenderMode.COVER, RenderMode.MUSIC_ENHANCE}:
            raise ValueError("cover_strength applies only to ACE-Step cover or music-enhancement jobs")
        if repaint_strength is not None and mode != RenderMode.REPAINT:
            raise ValueError("repaint_strength applies only to ACE-Step repaint jobs")
        if lyrics and mode not in {RenderMode.TEXT2MUSIC, RenderMode.REPAINT, RenderMode.COVER, RenderMode.MUSIC_ENHANCE, RenderMode.INSTRUMENT_LAYER, RenderMode.ADD_LAYER}:
            raise ValueError("lyrics apply only to ACE-Step text2music, cover, music-enhancement, repaint, or vocals/backing-vocals layer jobs")
        normalized_cover_strength = None
        normalized_repaint_strength = None
        if mode in {RenderMode.COVER, RenderMode.MUSIC_ENHANCE}:
            if not caption.strip():
                raise ValueError("ACE-Step cover requires a non-empty target-style caption")
            normalized_cover_strength = 1.0 if cover_strength is None else float(cover_strength)
            if not 0.0 <= normalized_cover_strength <= 1.0:
                raise ValueError("ACE-Step cover strength must be between 0.0 and 1.0")
            if len(lyrics or "") > 4096:
                raise ValueError("ACE-Step cover lyrics must be at most 4096 characters")
        normalized_music_tracks: list[str] = []
        if mode == RenderMode.REPAINT:
            normalized_repaint_strength = 0.5 if repaint_strength is None else float(repaint_strength)
            if not math.isfinite(normalized_repaint_strength) or not 0.0 <= normalized_repaint_strength <= 1.0:
                raise ValueError("ACE-Step repaint strength must be between 0.0 and 1.0")
            if len(lyrics or "") > 4096:
                raise ValueError("ACE-Step repaint lyrics must be at most 4096 characters")
        if music_track_classes is not None and mode != RenderMode.VOCAL2BGM:
            raise ValueError("music_track_classes apply only to Vocal2BGM complete jobs")
        if music_track is not None and mode not in {RenderMode.INSTRUMENT_LAYER, RenderMode.EXTRACT_STEM, RenderMode.ADD_LAYER}:
            raise ValueError("music_track applies only to instrument-layer generation or stem-extraction jobs")
        normalized_music_track = ""
        if mode == RenderMode.REPAINT:
            project = self.store.get(project_id)
            _, target_clip, source_start_s, source_end_s, _, _ = resolve_repaint_target(
                project,
                source_audio,
                clip_id,
                float(start_s or 0.0),
                float(end_s if end_s is not None else -1.0),
            )
            clip_id = target_clip.id
            source_audio = target_clip.path
        elif mode == RenderMode.VOCAL2BGM:
            project = self.store.get(project_id)
            source_audio, arrangement_start_ticks, source_start_s, source_end_s, clip_id = resolve_vocal2bgm_source(
                project,
                source_audio,
                track_id,
                clip_id,
                self._project_dir(project_id) / "vocal_independent_mixes",
                allow_any_track_audio=(mode == RenderMode.COVER),
            )
            normalized_music_tracks = normalize_complete_track_classes(music_track_classes)
        elif mode == RenderMode.ADD_LAYER:
            project = self.store.get(project_id)
            requested_track = str(music_track or "").strip().lower()
            normalized_custom = ""
            if requested_track == "custom":
                normalized_custom = normalize_custom_instrument_text(custom_instrument)
                normalized_music_track = "custom"
                vocal_layer = False
            else:
                if str(custom_instrument or "").strip():
                    raise ValueError("custom instrument text applies only to the Custom Add a Layer type")
                normalized_music_track = normalize_instrument_track_name(requested_track)
                if normalized_music_track not in ADD_LAYER_FIXED_TRACKS:
                    raise ValueError("Add a Layer supports backing_vocals, drums, bass, guitar, strings, synth, or custom in this workflow")
                vocal_layer = normalized_music_track == "backing_vocals"
            if not caption.strip():
                raise ValueError("Add a Layer requires a non-empty style caption")
            if len(caption) > 512:
                raise ValueError("Add a Layer style caption must be at most 512 characters")
            if normalized_custom and len(normalized_custom + ", " + caption) > 512:
                raise ValueError("combined custom-instrument/style caption must be at most 512 characters")
            if len(lyrics or "") > 4096:
                raise ValueError("Add a Layer backing reference lyrics must be at most 4096 characters")
            if vocal_layer and not (lyrics or "").strip():
                raise ValueError("backing-vocal layer generation requires reference lyrics")
            if not vocal_layer and (lyrics or "").strip():
                raise ValueError("backing reference lyrics apply only to the Backing Vocals layer type")
            if track_id or clip_id:
                raise ValueError("Add a Layer candidates are conditioned on project master context, not a single track/clip target")
            if start_s is None or end_s is None or not math.isfinite(float(start_s)) or not math.isfinite(float(end_s)):
                raise ValueError("Add a Layer requires a finite arrangement time selection")
            if float(start_s) < 0:
                raise ValueError("Add a Layer selection start must be nonnegative")
            selection_seconds = float(end_s) - float(start_s)
            if not 1.0 <= selection_seconds <= ADD_LAYER_MAX_SELECTION_SECONDS:
                raise ValueError("Add a Layer selection length must be between 1 and 120 seconds")
            if not source_audio:
                raise ValueError("Add a Layer requires a prepared project-context audio input")
            info = sf.info(str(source_audio))
            source_duration = info.frames / float(info.samplerate)
            if use_full_project_context:
                if source_duration + 0.000001 < float(end_s):
                    raise ValueError("full-project context input ends before the requested selection")
                if source_duration > ADD_LAYER_MAX_CONTEXT_SECONDS + 0.000001:
                    raise ValueError("full-project context exceeds the ACE-Step 600-second source limit")
            elif abs(source_duration - selection_seconds) > 0.02:
                raise ValueError("local Add a Layer context input duration does not match the requested selection")
            if not candidate_group_id:
                raise ValueError("Add a Layer candidate jobs require a durable candidate group id")
            candidate_index = int(candidate_index)
            if candidate_index < 1:
                raise ValueError("Add a Layer candidate index must be positive")
            arrangement_start_ticks = project.seconds_to_ticks(float(start_s))
            source_start_s = 0.0
            source_end_s = source_duration
            clip_id = None
            duration_seconds = selection_seconds
            custom_instrument = normalized_custom
        elif mode in {RenderMode.INSTRUMENT_LAYER, RenderMode.EXTRACT_STEM, RenderMode.COVER}:
            project = self.store.get(project_id)
            source_audio, arrangement_start_ticks, source_start_s, source_end_s, clip_id = resolve_vocal2bgm_source(
                project,
                source_audio,
                track_id,
                clip_id,
                self._project_dir(project_id) / "vocal_independent_mixes",
                allow_any_track_audio=(mode == RenderMode.COVER),
            )
            normalized_music_track = normalize_instrument_track_name(music_track) if mode == RenderMode.INSTRUMENT_LAYER else (normalize_extract_track_name(music_track) if mode == RenderMode.EXTRACT_STEM else "")
            if mode == RenderMode.INSTRUMENT_LAYER:
                vocal_layer = normalized_music_track in {"vocals", "backing_vocals"}
                if len(lyrics or "") > 4096:
                    raise ValueError("ACE-Step lego lyrics must be at most 4096 characters")
                if vocal_layer and not (lyrics or "").strip():
                    raise ValueError("vocal layer generation requires lyrics")
                if not vocal_layer and (lyrics or "").strip():
                    raise ValueError("lyrics apply only to vocals/backing_vocals lego layers")
            selection_requested = end_s is not None and float(end_s) != -1.0
            if mode == RenderMode.INSTRUMENT_LAYER and not selection_requested and start_s not in (None, 0, 0.0):
                raise ValueError("instrument-layer time selection requires both start_s and end_s")
            if selection_requested and mode != RenderMode.INSTRUMENT_LAYER:
                raise ValueError("arrangement start/end selection currently applies only to instrument-layer generation or repaint")
            if selection_requested:
                if start_s is None:
                    raise ValueError("instrument-layer time selection requires both start_s and end_s")
                if not math.isfinite(float(start_s)) or not math.isfinite(float(end_s)):
                    raise ValueError("instrument-layer selection start_s and end_s must be finite")
                if float(end_s) <= float(start_s):
                    raise ValueError("instrument-layer selection end must be greater than start")
                if not clip_id:
                    raise ValueError("time-selection instrument-layer generation requires source audio anchored to an arrangement clip")
                _, source_clip = find_clip(project, clip_id)
                if source_clip is None:
                    raise ValueError("time-selection instrument-layer source clip not found")
                clip_start_s, clip_end_s = clip_timeline_span_seconds(project, source_clip)
                selection_start_s = float(start_s)
                selection_end_s = float(end_s)
                tolerance = 0.000001
                if selection_start_s < clip_start_s - tolerance or selection_end_s > clip_end_s + tolerance:
                    raise ValueError("instrument-layer time selection must lie inside the source arrangement clip")
                if source_clip.warp_active:
                    raise ValueError("time-selection instrument-layer generation does not support warped source clips")
                offset_s = clip_source_offset_seconds(project, source_clip)
                source_start_s = offset_s + (selection_start_s - clip_start_s)
                source_end_s = offset_s + (selection_end_s - clip_start_s)
                arrangement_start_ticks = project.seconds_to_ticks(selection_start_s)
        elif mode == RenderMode.SVC:
            if not reference_voice or not str(reference_voice).strip():
                raise ValueError("SVC requires a reference_voice audio file")
            project = self.store.get(project_id)
            source_audio, arrangement_start_ticks, source_start_s, source_end_s, clip_id = resolve_svc_source(
                project,
                source_audio,
                clip_id,
            )
        elif mode == RenderMode.SEPARATE:
            project = self.store.get(project_id)
            source_audio, arrangement_start_ticks, source_start_s, source_end_s, clip_id = resolve_separation_source(
                project,
                source_audio,
                clip_id,
            )
        elif mode == RenderMode.MUSIC_ENHANCE:
            project = self.store.get(project_id)
            if not source_audio:
                raise ValueError("music enhancement requires a prepared selection mixture")
            if start_s is None or end_s is None or not math.isfinite(float(start_s)) or not math.isfinite(float(end_s)):
                raise ValueError("music enhancement requires finite start_s and end_s")
            if float(end_s) <= float(start_s):
                raise ValueError("music enhancement requires an arrangement selection with end greater than start")
            arrangement_start_ticks = max(0, int(requested_arrangement_start_ticks if requested_arrangement_start_ticks is not None else project.seconds_to_ticks(float(start_s))))
            source_start_s = 0.0
            info = sf.info(str(source_audio))
            source_end_s = info.frames / float(info.samplerate)
            clip_id = None
        elif mode == RenderMode.SOUND_GENERATE:
            project = self.store.get(project_id)
            if not caption.strip():
                raise ValueError("sound generation requires a non-empty prompt")
            if len(caption) > 1000:
                raise ValueError("sound generation prompt must be at most 1000 characters")
            if start_s is None or end_s is None or not math.isfinite(float(start_s)) or not math.isfinite(float(end_s)):
                raise ValueError("sound generation requires a finite arrangement time selection")
            if float(start_s) < 0:
                raise ValueError("sound generation selection start must be nonnegative")
            selection_seconds = float(end_s) - float(start_s)
            if not 1.0 <= selection_seconds <= 120.0:
                raise ValueError("sound generation selection length must be between 1 and 120 seconds")
            arrangement_start_ticks = project.seconds_to_ticks(float(start_s))
            duration_seconds = selection_seconds
            lyrics = ""
            clip_id = None
            crossfade_raw = float(sound_loop_crossfade_ms)
            if not math.isfinite(crossfade_raw) or crossfade_raw < 0.0:
                raise ValueError("sound_loop_crossfade_ms must be finite and non-negative")
            sound_loop_crossfade_ms = crossfade_raw
            if sound_loop_ready:
                crossfade = validate_loop_crossfade_ms(sound_loop_crossfade_ms or 250.0)
                quantized, sound_loop_beats = beat_quantized_duration_seconds(selection_seconds, float(project.bpm_at(arrangement_start_ticks)))
                duration_seconds = quantized
                sound_loop_crossfade_ms = crossfade
            if source_audio:
                source_audio, _reference_duration = validate_sound_reference(str(source_audio), self._project_dir(project_id, self.render_root.parent / "sound_inputs"))
                source_start_s = 0.0
                source_end_s = _reference_duration
        elif mode == RenderMode.SPEECH_GENERATE:
            self.store.get(project_id)
            if len(caption) > 3000:
                raise ValueError("speech generation script must be at most 3000 characters")
            if source_audio or reference_voice:
                raise ValueError("speech generation does not accept reference/source audio in the bounded Piper workflow")
            if track_id or clip_id:
                raise ValueError("speech generation does not accept track or clip targeting; it inserts at the arrangement playhead")
            if start_s is not None or end_s is not None or duration_seconds is not None:
                raise ValueError("speech generation uses arrangement_start_ticks and synthesized speech duration, not a time-selection duration")
            if requested_arrangement_start_ticks is None or int(requested_arrangement_start_ticks) < 0:
                raise ValueError("speech generation requires a nonnegative arrangement_start_ticks playhead position")
            if speech_rows is not None:
                validated_rows = validate_storyboard_rows(speech_rows)
                if not caption.strip():
                    caption = "\n".join(f"@{row.voice} {row.text}" for row in validated_rows)
                materialized_rows = [
                    {"voice": row.voice, "text": row.text, "speed": row.speed, "pitch": row.pitch, "pause_after_ms": row.pause_after_ms}
                    for row in validated_rows
                ]
            else:
                speech_segments = parse_speech_script(caption, speech_voice)
                materialized_rows = [
                    {"voice": segment.voice, "text": segment.text, "speed": speech_speed, "pitch": 0.0, "pause_after_ms": 0.0}
                    for segment in speech_segments
                ]
            speech_voices = []
            for row in materialized_rows:
                if row["voice"] not in speech_voices:
                    speech_voices.append(row["voice"])
            arrangement_start_ticks = int(requested_arrangement_start_ticks)
            lyrics = ""
            clip_id = None
        elif mode == RenderMode.TEXT2MUSIC:
            self.store.get(project_id)
            if not caption.strip():
                raise ValueError("text2music requires a non-empty style caption")
            resolved_t2m_backend = self._resolve_music_backend(mode, music_backend)
            max_text2music_seconds = 600.0 if resolved_t2m_backend == "flash" else 180.0
            if duration_seconds is None or not 1.0 <= float(duration_seconds) <= max_text2music_seconds:
                raise ValueError(f"text2music duration_seconds must be between 1 and {int(max_text2music_seconds)} seconds")
            arrangement_start_ticks = max(0, int(requested_arrangement_start_ticks or 0))
            lyrics = str(lyrics or "")
            source_audio = None
            clip_id = None
        elif mode == RenderMode.INSTRUMENT_RENDER:
            project = self.store.get(project_id)
            if not track_id:
                raise ValueError("instrument render requires track_id")
            try:
                instrument_track = project.track(track_id)
            except KeyError as exc:
                raise ValueError(f"instrument track not found: {track_id}") from exc
            if instrument_track.type != TrackType.AI_INSTRUMENT:
                raise ValueError("instrument render requires an AI instrument track")
            if not any((not clip.disabled) and clip.notes for clip in instrument_track.midi_clips):
                raise ValueError("AI instrument track has no MIDI notes to render")
            availability = self.instrument_engine.availability_error()
            if availability:
                raise ValueError(availability)
            source_audio = None
            clip_id = None
        elif mode == RenderMode.SVS_SCORE and track_id:
            try:
                vocal_track = self.store.get(project_id).track(track_id)
            except KeyError:
                vocal_track = None
            if vocal_track is not None:
                active_notes = vocal_track.active_vocal_notes()
                if active_notes and not _has_singable_content(active_notes):
                    raise ValueError("vocal render requires at least one note with lyrics or phonemes")
        if mode != RenderMode.SPEECH_GENERATE:
            speech_voices = []
        job = RenderJob(
            project_id=project_id,
            track_id=track_id,
            mode=mode,
            source_audio=source_audio,
            reference_voice=reference_voice,
            caption=caption,
            lyrics=lyrics if mode in {RenderMode.TEXT2MUSIC, RenderMode.REPAINT, RenderMode.COVER, RenderMode.MUSIC_ENHANCE, RenderMode.INSTRUMENT_LAYER, RenderMode.ADD_LAYER} else "",
            start_s=start_s,
            end_s=end_s,
            clip_id=clip_id,
            source_start_s=source_start_s,
            source_end_s=source_end_s,
            arrangement_start_ticks=arrangement_start_ticks,
            duration_seconds=float(duration_seconds) if mode in {RenderMode.TEXT2MUSIC, RenderMode.SOUND_GENERATE, RenderMode.ADD_LAYER} and duration_seconds is not None else None,
            music_track_classes=normalized_music_tracks,
            music_track=normalized_music_track,
            cover_strength=normalized_cover_strength,
            repaint_strength=normalized_repaint_strength,
            sound_pitch_shift=sound_pitch_shift if mode == RenderMode.SOUND_GENERATE else 0.0,
            sound_loudness=sound_loudness if mode == RenderMode.SOUND_GENERATE else 1.0,
            sound_loop_ready=bool(sound_loop_ready) if mode == RenderMode.SOUND_GENERATE else False,
            sound_loop_crossfade_ms=float(sound_loop_crossfade_ms) if mode == RenderMode.SOUND_GENERATE else 0.0,
            sound_loop_beats=int(sound_loop_beats) if mode == RenderMode.SOUND_GENERATE else 0,
            speech_voice=speech_voice if mode == RenderMode.SPEECH_GENERATE else "",
            speech_voices=speech_voices if mode == RenderMode.SPEECH_GENERATE else [],
            speech_rows=materialized_rows if mode == RenderMode.SPEECH_GENERATE else [],
            speech_speed=speech_speed if mode == RenderMode.SPEECH_GENERATE else 1.0,
            speech_pitch=speech_pitch if mode == RenderMode.SPEECH_GENERATE else 0.0,
            speech_loudness=speech_loudness if mode == RenderMode.SPEECH_GENERATE else 1.0,
            pitch_shift=pitch_shift if mode == RenderMode.SVC else 0,
            auto_shift=bool(auto_shift) if mode == RenderMode.SVC else False,
            custom_instrument=custom_instrument if mode == RenderMode.ADD_LAYER else "",
            use_full_project_context=bool(use_full_project_context) if mode == RenderMode.ADD_LAYER else False,
            candidate_group_id=candidate_group_id if mode == RenderMode.ADD_LAYER else "",
            candidate_index=int(candidate_index) if mode == RenderMode.ADD_LAYER else 0,
            enhance_key=str(enhance_key or "") if mode == RenderMode.MUSIC_ENHANCE else "",
            enhance_key_confidence=float(enhance_key_confidence or 0.0) if mode == RenderMode.MUSIC_ENHANCE else 0.0,
            enhance_key_source=str(enhance_key_source or "") if mode == RenderMode.MUSIC_ENHANCE else "",
            enhance_bpm=int(enhance_bpm or 0) if mode == RenderMode.MUSIC_ENHANCE else 0,
            enhance_source_snapshot=dict(enhance_source_snapshot or {}) if mode == RenderMode.MUSIC_ENHANCE else {},
            music_backend=music_backend if mode in {RenderMode.TEXT2MUSIC, RenderMode.COVER, RenderMode.MUSIC_ENHANCE} else "auto",
            auto_extract_vocal_midi=bool(auto_extract_vocal_midi) if mode == RenderMode.SEPARATE else False,
        )
        job.fixture = self.fixture_mode
        if mode == RenderMode.INSTRUMENT_RENDER:
            job.engine = "MIDI-DDSP URMP"
        elif mode in {RenderMode.SVS_SCORE, RenderMode.SVC}:
            engine_name = self.vocal_engine_name
            if mode == RenderMode.SVS_SCORE and track_id:
                try:
                    proj_for_engine = self.store.get(project_id)
                    track_for_engine = proj_for_engine.track(track_id)
                    kind, vb_id = self._resolve_track_vocal_engine(track_for_engine)
                    if kind == "diffsinger":
                        engine_name = f"DiffSinger ({vb_id})" if vb_id else "DiffSinger"
                except (KeyError, ValueError):
                    pass
            job.engine = engine_name
        elif mode == RenderMode.SPEECH_GENERATE:
            job.engine = self.speech_engine_name
        elif mode == RenderMode.SEPARATE and not self.fixture_mode:
            job.engine = "Demucs"
        elif job.mode in {RenderMode.TEXT2MUSIC, RenderMode.COVER, RenderMode.MUSIC_ENHANCE} and self._resolve_music_backend(job.mode, job.music_backend) == "flash":
            job.engine = "ACE Music v1 Flash"
        else:
            job.engine = self.music_engine_name
        with self._state_lock:
            self.jobs[job.id] = job
            self._dirty_job_ids.add(job.id)
        try:
            self._publish_job(job)
        except BaseException:
            with self._state_lock:
                self.jobs.pop(job.id, None)
                self._dirty_job_ids.discard(job.id)
            raise
        return job

    def _vocal_engine_supports_preroll(self) -> bool:
        try:
            sig = inspect.signature(self.vocal_engine.render_score)
        except (TypeError, ValueError):
            return False
        return any(
            name == "keep_preroll_s" or param.kind == inspect.Parameter.VAR_KEYWORD
            for name, param in sig.parameters.items()
        )

    def _resolve_track_vocal_engine(self, track: Track) -> tuple[str, str | None]:
        configured = str(getattr(track, "vocal_engine", "auto") or "auto").strip().lower()
        vb_id = str(getattr(track, "diffsinger_voicebank_id", "") or "").strip()
        ds_lang = str(getattr(track, "diffsinger_language", "") or track.language or "").strip().lower()
        if configured == "diffsinger":
            return "diffsinger", (vb_id or None)
        if configured == "soulx":
            return "soulx", None
        if vb_id:
            return "diffsinger", vb_id
        if not self.fixture_mode and isinstance(self.vocal_engine, SoulXSingerEngine):
            # Production runtime auto mode prefers installed DiffSinger (ONNX) first;
            # SoulX-Singer is reserved for explicit zero-shot voice cloning / SVC or fallback.
            if (
                self.diffsinger_engine.availability_error(language=ds_lang) is None
                or self.diffsinger_engine.availability_error() is None
            ):
                return "diffsinger", None
        if not self.fixture_mode and ds_lang in {"ja", "jp", "japanese"}:
            if self.diffsinger_engine.availability_error(language="ja") is None:
                return "diffsinger", None
        if not self.fixture_mode:
            if isinstance(self.vocal_engine, SoulXSingerEngine):
                device = str(getattr(self.vocal_engine, "device", "cuda") or "cuda").strip().lower()
                if device != "cpu":
                    cuda_ok, _ = _probe_cuda_sm_major(device)
                    if not cuda_ok and (
                        self.diffsinger_engine.availability_error(language=ds_lang) is None
                        or self.diffsinger_engine.availability_error() is None
                    ):
                        return "diffsinger", None
            avail_fn = getattr(self.vocal_engine, "availability_error", None)
            soulx_err = avail_fn() if callable(avail_fn) else None
            if soulx_err is not None and (
                self.diffsinger_engine.availability_error(language=ds_lang) is None
                or self.diffsinger_engine.availability_error() is None
            ):
                return "diffsinger", None
        return "soulx", None

    def predict_vocal_ai_pitch(
        self,
        project_id: str,
        track_id: str,
        *,
        voicebank_id: str = "",
        steps: int = 12,
        start_ticks: int | None = None,
        end_ticks: int | None = None,
    ) -> dict:
        project = self.store.get(project_id)
        track = project.track(track_id)
        pred = self.diffsinger_engine.predict_pitch_and_duration(
            project,
            track,
            voicebank_id=voicebank_id,
            steps=steps,
        )
        out_dir = self._project_dir(project_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        pred_path = self._predicted_f0_path(project_id, track_id)

        raw_times = pred.get("times") or []
        raw_f0 = pred.get("f0_hz") or []
        raw_midi = pred.get("pitch_midi") or []
        clean_fresh = [
            (float(t), float(f), float(m))
            for t, f, m in zip(raw_times, raw_f0, raw_midi, strict=False)
            if math.isfinite(float(t)) and math.isfinite(float(f)) and math.isfinite(float(m))
        ]
        pred["times"] = [row[0] for row in clean_fresh]
        pred["f0_hz"] = [row[1] for row in clean_fresh]
        pred["pitch_midi"] = [row[2] for row in clean_fresh]

        current_input_hash = vocal_render_input_hash(project, track)
        if start_ticks is not None and end_ticks is not None and int(end_ticks) > int(start_ticks) and pred_path.is_file():
            try:
                existing = json.loads(read_text_shared(pred_path, encoding="utf-8"))
                existing_hash = str(existing.get("vocal_input_hash") or "")
                # Only splice out-of-range frames from the cached file when it matches the
                # current track input hash; otherwise keep the full fresh prediction so stale
                # out-of-range frames are never laundered as fresh under the new hash.
                if existing_hash and existing_hash == current_input_hash:
                    start_s = float(project.ticks_to_seconds(int(start_ticks)))
                    end_s = float(project.ticks_to_seconds(int(end_ticks)))
                    kept: list[tuple[float, float, float]] = [
                        (float(t), float(f), float(m))
                        for t, f, m in zip(
                            existing.get("times") or [],
                            existing.get("f0_hz") or [],
                            existing.get("pitch_midi") or [],
                            strict=False,
                        )
                        if math.isfinite(float(t)) and math.isfinite(float(f)) and math.isfinite(float(m)) and not (start_s <= float(t) <= end_s)
                    ]
                    fresh: list[tuple[float, float, float]] = [
                        row for row in clean_fresh if start_s <= row[0] <= end_s
                    ]
                    merged = sorted(kept + fresh, key=lambda row: row[0])
                    if merged:
                        pred["times"] = [row[0] for row in merged]
                        pred["f0_hz"] = [row[1] for row in merged]
                        pred["pitch_midi"] = [row[2] for row in merged]
                    pred["recalculated_range"] = {
                        "start_ticks": int(start_ticks),
                        "end_ticks": int(end_ticks),
                    }
            except (OSError, ValueError, KeyError, TypeError):
                pass

        pred["vocal_input_hash"] = current_input_hash
        atomic_write_text(pred_path, json.dumps(pred, ensure_ascii=False, allow_nan=False))
        return {**pred, "path": str(pred_path)}

    def bake_predicted_pitch(
        self,
        project_id: str,
        track_id: str,
        *,
        voicebank_id: str = "",
        steps: int = 12,
        start_ticks: int | None = None,
        end_ticks: int | None = None,
        sample_step_ms: float = 40.0,
        recalculate: bool = False,
    ) -> dict:
        """Bake DiffSinger AI predicted F0 frames into editable pitch_cents EnvelopePoints."""
        project = self.store.get(project_id)
        track = project.track(track_id)
        if track.type != TrackType.VOCAL:
            raise ValueError("AI Pitch bake is only supported on vocal tracks")

        pred: dict | None = None
        if not recalculate:
            try:
                candidate_pred = self.predicted_f0_payload(project_id, track_id)
                stored_hash = str(candidate_pred.get("vocal_input_hash") or "")
                if not stored_hash or stored_hash == vocal_render_input_hash(project, track):
                    pred = candidate_pred
            except KeyError:
                pred = None
        if pred is None:
            pred = self.predict_vocal_ai_pitch(
                project_id,
                track_id,
                voicebank_id=voicebank_id,
                steps=steps,
                start_ticks=start_ticks,
                end_ticks=end_ticks,
            )

        times = [float(v) for v in (pred.get("times") or [])]
        midis = [float(v) for v in (pred.get("pitch_midi") or [])]
        if not times or len(times) != len(midis):
            f0s = [float(v) for v in (pred.get("f0_hz") or [])]
            if not times or len(times) != len(f0s):
                raise ValueError("Predicted AI pitch curve contains no usable frames")
            midis = [69.0 + 12.0 * math.log2(max(1.0, hz) / 440.0) for hz in f0s]

        expected_input_hash = str(pred.get("vocal_input_hash") or vocal_render_input_hash(project, track))

        def _apply_bake(latest_project: Project) -> tuple[int, int, int]:
            latest_track = latest_project.track(track_id)
            if latest_track.type != TrackType.VOCAL:
                raise ValueError("AI Pitch bake is only supported on vocal tracks")
            if expected_input_hash and vocal_render_input_hash(latest_project, latest_track) != expected_input_hash:
                raise ValueError("Track notes or settings changed while AI Pitch prediction was running; please retry")
            notes = sorted(latest_track.active_vocal_notes(), key=lambda n: (n.start_ticks, n.pitch, n.id))
            if not notes:
                raise ValueError("Track has no vocal notes to anchor baked AI pitch points")

            sel_start = int(start_ticks) if start_ticks is not None else min(int(n.start_ticks) for n in notes)
            sel_end = int(end_ticks) if end_ticks is not None else max(int(n.end_ticks) for n in notes)
            if sel_end <= sel_start:
                raise ValueError("Bake range end_ticks must be greater than start_ticks")

            start_s = float(latest_project.ticks_to_seconds(sel_start))
            end_s = float(latest_project.ticks_to_seconds(sel_end))
            scoped = [(t, m) for t, m in zip(times, midis, strict=False) if start_s <= t <= end_s and math.isfinite(m)]
            if not scoped:
                raise ValueError("No predicted AI pitch frames fell within the requested tick range")

            step_s = max(0.015, float(sample_step_ms) / 1000.0)
            # Keep range endpoints, periodic samples (~40 ms), and local extrema cleanly.
            decimated: list[tuple[float, float]] = [scoped[0]]
            last_kept_t = scoped[0][0]
            for idx in range(1, len(scoped) - 1):
                t_cur, m_cur = scoped[idx]
                prev_m = scoped[idx - 1][1]
                next_m = scoped[idx + 1][1]
                is_extremum = (m_cur > prev_m and m_cur > next_m) or (m_cur < prev_m and m_cur < next_m)
                if (t_cur - last_kept_t) >= step_s or (is_extremum and abs(m_cur - decimated[-1][1]) >= 0.08):
                    decimated.append((t_cur, m_cur))
                    last_kept_t = t_cur
            if len(scoped) > 1 and scoped[-1][0] > decimated[-1][0]:
                decimated.append(scoped[-1])

            def reference_note_pitch(tick_val: float) -> float:
                for n in notes:
                    if int(n.start_ticks) <= tick_val <= int(n.end_ticks):
                        return float(n.pitch)
                nearest = min(notes, key=lambda n: min(abs(tick_val - n.start_ticks), abs(tick_val - n.end_ticks)))
                return float(nearest.pitch)

            baked_by_tick: dict[int, EnvelopePoint] = {}
            for t_s, midi_val in decimated:
                tick = max(0, int(round(latest_project.seconds_to_ticks_float(max(0.0, t_s)))))
                if not (sel_start <= tick <= sel_end):
                    continue
                midi_clamped = round(max(0.0, min(127.0, float(midi_val))), 3)
                cents = max(-600.0, min(600.0, (midi_clamped - reference_note_pitch(tick)) * 100.0))
                baked_by_tick[tick] = EnvelopePoint(
                    ticks=tick,
                    value=round(cents, 2),
                    curve="linear",
                    voiced=True,
                    absolute_pitch=midi_clamped,
                )

            baked_list = sorted(baked_by_tick.values(), key=lambda pt: pt.ticks)
            if not baked_list:
                raise ValueError("No editable pitch points could be generated inside the selected range")

            existing_points = [
                pt.model_copy(deep=True)
                for pt in latest_track.active_vocal_automation().pitch_cents
                if not (sel_start <= int(pt.ticks) <= sel_end)
            ]
            merged_payload = [
                pt.model_dump(mode="json")
                for pt in sorted(existing_points + baked_list, key=lambda item: item.ticks)
            ]
            set_automation_lane_operation(latest_project, track_id, "pitch_cents", merged_payload)
            return len(baked_list), sel_start, sel_end

        project, (baked_count, sel_start, sel_end) = self._commit_project_mutation(project_id, _apply_bake)
        self._publish_project(project)
        return {
            "project": project.model_dump(mode="json"),
            "track": project.track(track_id).model_dump(mode="json"),
            "baked_points": baked_count,
            "range_start_ticks": sel_start,
            "range_end_ticks": sel_end,
            "voicebank_id": str(pred.get("voicebank_id") or voicebank_id),
        }

    def predicted_f0_payload(self, project_id: str, track_id: str) -> dict:
        project = self.store.get(project_id)
        track = project.track(track_id)
        current_hash = vocal_render_input_hash(project, track) if track.type == TrackType.VOCAL else ""
        pred_path = self._predicted_f0_path(project_id, track_id)
        payload: dict | None = None
        if pred_path.is_file():
            payload = json.loads(read_text_shared(pred_path, encoding="utf-8"))
        else:
            # Fallback to latest vocal render job with predicted_f0_path for this track
            for job in sorted(self.snapshot_jobs(), key=lambda j: j.created_at, reverse=True):
                if job.project_id == project_id and job.track_id == track_id and job.predicted_f0_path:
                    p = Path(job.predicted_f0_path)
                    if p.is_file():
                        payload = json.loads(read_text_shared(p, encoding="utf-8"))
                        break
        if payload is None:
            raise KeyError("no predicted AI pitch available for this track yet")
        stored_hash = str(payload.get("vocal_input_hash") or "")
        if current_hash and stored_hash:
            payload["stale"] = stored_hash != current_hash
        return payload

    def set_diffsinger_voice_mix(
        self,
        project_id: str,
        track_id: str,
        speaker_mix: dict[str, float],
    ) -> Track:
        def _apply_mix(project: Project) -> Track:
            track = project.track(track_id)
            if track.type != TrackType.VOCAL:
                raise ValueError("VoiceMix is only supported on vocal tracks")
            engine_kind, vb_id = self._resolve_track_vocal_engine(track)
            if engine_kind != "diffsinger":
                raise ValueError("VoiceMix is only supported on DiffSinger vocal tracks; SoulX zero-shot voices cannot mix speaker embeddings")
            lang_hint = getattr(track, "diffsinger_language", "") or track.language
            vb = self.diffsinger_library.select_voicebank(
                voicebank_id=vb_id or getattr(track, "diffsinger_voicebank_id", ""),
                language=lang_hint,
            )
            normalized = validate_speaker_mix(vb, speaker_mix)
            return update_track_operation(project, track_id, {"diffsinger_speaker_mix": normalized})

        project, updated = self._commit_project_mutation(project_id, _apply_mix)
        self._publish_project(project)
        return updated

    def apply_predicted_phonemes(
        self,
        project_id: str,
        track_id: str,
        *,
        voicebank_id: str = "",
        steps: int = 12,
        overwrite_locked: bool = False,
    ) -> dict:
        pred = self.predict_vocal_ai_pitch(
            project_id,
            track_id,
            voicebank_id=voicebank_id,
            steps=steps,
        )
        by_note: dict[str, list[dict]] = {}
        for item in pred.get("phoneme_timings") or []:
            nid = str(item.get("note_id") or "")
            if nid:
                by_note.setdefault(nid, []).append(item)

        expected_input_hash = str(pred.get("vocal_input_hash") or "")

        def _apply_phonemes(project: Project) -> tuple[Track, int]:
            track = project.track(track_id)
            if expected_input_hash and vocal_render_input_hash(project, track) != expected_input_hash:
                raise ValueError("Track notes or lyrics changed while AI phoneme prediction was running; please retry")
            flexible = track_allows_flexible_phoneme_timing(track)
            updated_notes = 0
            for note in track.notes:
                items = by_note.get(note.id)
                if not items:
                    continue
                if not overwrite_locked and any(getattr(p, "locked", False) for p in note.phonemes):
                    continue
                if flexible:
                    candidate = [
                        Phoneme(
                            symbol=str(item["symbol"]),
                            start_ms=round(float(item.get("relative_start_ms", 0.0)), 3),
                            duration_ms=round(max(5.0, float(item.get("duration_ms", 40.0))), 3),
                            is_vowel=bool(item.get("is_vowel", False)),
                            locked=False,
                        )
                        for item in items
                    ]
                else:
                    first_vowel_idx = next(
                        (idx for idx, item in enumerate(items) if bool(item.get("is_vowel", False))),
                        None,
                    )
                    if first_vowel_idx is None:
                        raise PhonemeError("phoneme inventory has no vowel phoneme")
                    durs = [round(max(5.0, float(item.get("duration_ms", 40.0))), 3) for item in items]
                    onset_cursor = -sum(durs[:first_vowel_idx])
                    post_cursor = 0.0
                    candidate = []
                    for idx, item in enumerate(items):
                        dur = durs[idx]
                        if idx < first_vowel_idx:
                            start_ms = round(onset_cursor, 3)
                            onset_cursor = start_ms + dur
                        elif idx == first_vowel_idx:
                            start_ms = 0.0
                            post_cursor = dur
                        else:
                            start_ms = round(post_cursor, 3)
                            post_cursor = start_ms + dur
                        candidate.append(
                            Phoneme(
                                symbol=str(item["symbol"]),
                                start_ms=start_ms,
                                duration_ms=dur,
                                is_vowel=bool(item.get("is_vowel", False)),
                                locked=False,
                            )
                        )
                validate_phoneme_inventory(candidate)
                validate_phoneme_timing(candidate, require_beat_anchor=not flexible)
                note.phonemes = candidate
                updated_notes += 1
            validate_project(project)
            return track, updated_notes

        project, (track, updated_notes) = self._commit_project_mutation(project_id, _apply_phonemes)
        self._publish_project(project)
        return {
            "project": project.model_dump(mode="json"),
            "track": track.model_dump(mode="json"),
            "updated_notes": updated_notes,
            "predicted": pred,
        }

    def update_note_phoneme_timings(
        self,
        project_id: str,
        track_id: str,
        note_id: str,
        timings: list[dict],
        *,
        lock: bool = True,
    ) -> Note:
        if not timings:
            raise ValueError("timings cannot be empty")
        cleaned: list[Phoneme] = []
        for item in timings:
            sym = str(item.get("symbol") or "").strip()
            if not sym:
                raise ValueError("phoneme symbol cannot be empty")
            start_ms = float(item.get("start_ms", 0.0))
            duration_ms = float(item.get("duration_ms", 0.0))
            if not math.isfinite(start_ms) or not math.isfinite(duration_ms) or duration_ms < 5.0:
                raise ValueError("phoneme duration_ms must be finite and >= 5.0 ms")
            cleaned.append(
                Phoneme(
                    symbol=sym,
                    start_ms=round(start_ms, 3),
                    duration_ms=round(duration_ms, 3),
                    is_vowel=bool(item.get("is_vowel", False)),
                    locked=bool(lock if item.get("locked") is None else item.get("locked")),
                )
            )

        def _apply_timings(project: Project) -> Note:
            track = project.track(track_id)
            if track.type != TrackType.VOCAL:
                raise ValueError("Phoneme timings only apply to vocal tracks")
            note = next((n for n in track.notes if n.id == note_id), None)
            if note is None:
                raise KeyError(f"note not found: {note_id}")
            candidate = [item.model_copy(deep=True) for item in cleaned]
            flexible = track_allows_flexible_phoneme_timing(track)
            validate_phoneme_inventory(candidate)
            validate_phoneme_timing(candidate, require_beat_anchor=not flexible)
            note.phonemes = candidate
            validate_project(project)
            return note

        project, note = self._commit_project_mutation(project_id, _apply_timings)
        self._publish_project(project)
        return note

    def _resolve_diffsinger_unison_voicebank(self, track: Track, voice: UnisonVoice) -> str:
        """Resolve a DiffSinger unison layer's voicebank ID without clobbering explicit per-voice IDs."""
        raw_voice_id = str(getattr(voice, "voice_id", "") or "").strip()
        track_vb_id = str(getattr(track, "diffsinger_voicebank_id", "") or "").strip()
        lib = getattr(self.diffsinger_engine, "library", None) or self.diffsinger_library
        try:
            installed_vb_ids = {b.id for b in lib.list_voicebanks()}
        except Exception:
            installed_vb_ids = set()
        if raw_voice_id and raw_voice_id in installed_vb_ids:
            return raw_voice_id
        is_generic_placeholder = (
            raw_voice_id in {"", "zero-shot-reference"}
            or raw_voice_id.startswith("premade-")
            or raw_voice_id.startswith("voice_")
        )
        if is_generic_placeholder:
            return track_vb_id
        if track_vb_id and raw_voice_id == str(getattr(track, "voice_id", "") or "").strip():
            return track_vb_id
        return raw_voice_id or track_vb_id

    async def _render_vocal_source(
        self,
        job_id: str,
        project: Project,
        track: Track,
        wav: Path,
        progress=None,
        continuation_seed: dict | None = None,
        keep_preroll_s: float = 0.0,
    ) -> dict:
        """Render one vocal or independently synthesized unison layers, then mix layers.

        ACE does not document its internal unison renderer or exact Offset/Spread
        distributions. BDF Studio still performs real independent synthesis per voice and
        uses the explicit bounded mixing approximation documented in core.unison.
        """
        progress_callback = progress or self._progress_callback(job_id)
        engine_kind, _ = self._resolve_track_vocal_engine(track)
        if engine_kind == "diffsinger":
            if not track.unison_enabled:
                res = await asyncio.to_thread(
                    self.diffsinger_engine.synthesize,
                    project,
                    track,
                    wav,
                    target_sample_rate=48000,
                    cancellation=self.cancellation_token(job_id),
                    progress=progress_callback,
                    continuation_seed=continuation_seed,
                )
                return {
                    "engine_kind": "diffsinger",
                    "engine_name": f"DiffSinger ({res.voicebank_id})",
                    "voicebank_id": res.voicebank_id,
                    "vocoder_id": res.vocoder_id,
                    "expression_mode": res.expression_mode,
                    "neural_channels": list(res.neural_channels),
                    "predicted_times": res.predicted_times.tolist(),
                    "predicted_f0_hz": res.predicted_f0_hz.tolist(),
                    "stage_timings_ms": dict(getattr(res, "stage_timings_ms", {}) or {}),
                }
            validate_unison(track)
            outdir = wav.parent
            layers = []
            sample_rates = []
            count = len(track.unison_voices)
            last_res = None
            for index, voice in enumerate(track.unison_voices):
                self.raise_if_cancelled(job_id)
                layer_vb_id = self._resolve_diffsinger_unison_voicebank(track, voice)
                layer_track = track.model_copy(deep=True)
                layer_track.unison_enabled = False
                layer_track.unison_voices = []
                layer_track.voice_id = voice.voice_id
                layer_track.diffsinger_voicebank_id = layer_vb_id
                layer_track.reference_voice_path = voice.reference_voice_path
                layer_wav = outdir / f"unison_layer_{index + 1}.wav"
                base = 0.08 + 0.68 * index / max(1, count)
                span = 0.68 / max(1, count)

                def layer_progress(prog: float, message: str, *, layer_index=index, base_progress=base, progress_span=span) -> None:
                    progress_callback(base_progress + max(0.0, min(1.0, prog)) * progress_span, f"unison voice {layer_index + 1}/{count}: {message}")

                last_res = await asyncio.to_thread(
                    self.diffsinger_engine.synthesize,
                    project,
                    layer_track,
                    layer_wav,
                    voicebank_id=layer_vb_id,
                    target_sample_rate=48000,
                    cancellation=self.cancellation_token(job_id),
                    progress=layer_progress,
                    continuation_seed=continuation_seed,
                )
                audio, sr = await asyncio.to_thread(read_audio, layer_wav)
                layers.append(audio)
                sample_rates.append(sr)
            mixed, sr = await asyncio.to_thread(
                mix_unison_layers,
                layers,
                sample_rates,
                [voice.gain for voice in track.unison_voices],
                track.unison_offset_ms,
                track.unison_spread,
            )
            wav.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(sf.write, str(wav), mixed, sr, subtype="PCM_24")
            return {
                "engine_kind": "diffsinger",
                "engine_name": f"DiffSinger ({last_res.voicebank_id})" if last_res else "DiffSinger",
                "voicebank_id": last_res.voicebank_id if last_res else "",
                "vocoder_id": last_res.vocoder_id if last_res else "",
                "expression_mode": last_res.expression_mode if last_res else "neural_variance",
                "neural_channels": list(last_res.neural_channels) if last_res else [],
                "predicted_times": last_res.predicted_times.tolist() if last_res else [],
                "predicted_f0_hz": last_res.predicted_f0_hz.tolist() if last_res else [],
                "stage_timings_ms": dict(getattr(last_res, "stage_timings_ms", {}) or {}) if last_res else {},
            }

        engine_kwargs: dict[str, object] = {}
        if continuation_seed is not None:
            engine_kwargs["continuation_seed"] = continuation_seed
        if keep_preroll_s > 0.0 and self._vocal_engine_supports_preroll():
            engine_kwargs["keep_preroll_s"] = float(keep_preroll_s)
        if not track.unison_enabled:
            await asyncio.to_thread(
                self.vocal_engine.render_score,
                project,
                track,
                wav,
                cancellation=self.cancellation_token(job_id),
                progress=progress_callback,
                **engine_kwargs,
            )
            return {
                "engine_kind": "soulx",
                "engine_name": self.vocal_engine_name,
                "expression_mode": "post_render_dsp",
                "neural_channels": [],
            }
        validate_unison(track)
        outdir = wav.parent
        layers = []
        sample_rates = []
        engine_progress = progress_callback
        count = len(track.unison_voices)
        for index, voice in enumerate(track.unison_voices):
            self.raise_if_cancelled(job_id)
            layer_track = track.model_copy(deep=True)
            layer_track.unison_enabled = False
            layer_track.unison_voices = []
            layer_track.voice_id = voice.voice_id
            layer_track.reference_voice_path = voice.reference_voice_path
            layer_track = self._with_resolved_vocal_reference(layer_track)
            layer_wav = outdir / f"unison_layer_{index + 1}.wav"
            base = 0.08 + 0.68 * index / max(1, count)
            span = 0.68 / max(1, count)

            def layer_progress(progress: float, message: str, *, layer_index=index, base_progress=base, progress_span=span) -> None:
                engine_progress(base_progress + max(0.0, min(1.0, progress)) * progress_span, f"unison voice {layer_index + 1}/{count}: {message}")

            reference = Path(layer_track.reference_voice_path) if layer_track.reference_voice_path else None
            await asyncio.to_thread(
                self.vocal_engine.render_score,
                project,
                layer_track,
                layer_wav,
                reference_voice=reference,
                cancellation=self.cancellation_token(job_id),
                progress=layer_progress,
                **engine_kwargs,
            )
            audio, sr = await asyncio.to_thread(read_audio, layer_wav)
            layers.append(audio)
            sample_rates.append(sr)
        mixed, sr = await asyncio.to_thread(
            mix_unison_layers,
            layers,
            sample_rates,
            [voice.gain for voice in track.unison_voices],
            track.unison_offset_ms,
            track.unison_spread,
        )
        wav.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(sf.write, str(wav), mixed, sr, subtype="PCM_24")
        return {
            "engine_kind": "soulx",
            "engine_name": self.vocal_engine_name,
            "expression_mode": "post_render_dsp",
            "neural_channels": [],
        }

    async def _postprocess_vocal_audio(
        self,
        project: Project,
        track: Track,
        audio: np.ndarray,
        sample_rate: int,
        wav: Path,
        *,
        write_output: bool = True,
        skip_dsp_channels: set[str] | None = None,
    ) -> tuple[np.ndarray, list[str], BreathProcessingResult]:
        """Apply truthful post-render vocal performance processing to one audio file."""
        skip = {c.lower() for c in (skip_dsp_channels or set())}
        reference_audio, reference_sr = await asyncio.to_thread(load_reference_audio, track.reference_voice_path)
        audio, breath_result = await asyncio.to_thread(
            apply_breath_events,
            audio,
            sample_rate,
            project,
            track,
            reference_audio,
            reference_sr,
        )
        audio, velocity_applied = apply_note_velocity(audio, sample_rate, project, track)
        audio, dynamic_applied = apply_dynamic_envelope(audio, sample_rate, project, track)
        if "air" not in skip:
            audio, air_applied = apply_air_envelope(audio, sample_rate, project, track)
        else:
            air_applied = False
        if "energy" not in skip:
            audio, energy_applied = apply_energy_envelope(audio, sample_rate, project, track)
        else:
            energy_applied = False
        if "tension" not in skip:
            audio, tension_applied = apply_tension_envelope(audio, sample_rate, project, track)
        else:
            tension_applied = False
        if "falsetto" not in skip:
            audio, falsetto_applied = apply_falsetto_envelope(audio, sample_rate, project, track)
        else:
            falsetto_applied = False
        applied_lanes = [
            name
            for name, applied in (
                ("Velocity", velocity_applied),
                ("Dynamic", dynamic_applied),
                ("Air", air_applied),
                ("Energy", energy_applied),
                ("Tension", tension_applied),
                ("Falsetto", falsetto_applied),
            )
            if applied
        ]
        if write_output and (applied_lanes or breath_result.applied):
            await asyncio.to_thread(sf.write, str(wav), audio, sample_rate, subtype="PCM_24")
        return audio, applied_lanes, breath_result

    def _assemble_vocal_clip_timeline(
        self,
        project: Project,
        entries: list[tuple[str, int, Path, str] | tuple[str, int, Path, str, float]],
        wav: Path,
    ) -> int:
        """Mix independently rendered clip files at their arrangement positions."""
        sample_rate = 0
        decoded = []
        channels = 1
        for entry in entries:
            _clip_id, start_ticks, path, _fingerprint = entry[:4]
            preroll_s = float(entry[4]) if len(entry) >= 5 else 0.0
            data, sr = read_audio(path)
            if not sample_rate:
                sample_rate = sr
            elif sr != sample_rate:
                raise RuntimeError(f"clip-local vocal renders use inconsistent sample rates ({sample_rate} Hz vs {sr} Hz); output was not assembled")
            if data.ndim == 1:
                data = data[:, None]
            channels = max(channels, data.shape[1])
            decoded.append((start_ticks, preroll_s, data))
        if not decoded or not sample_rate:
            raise RuntimeError("clip-local vocal render produced no audio")
        length = 1
        positioned = []
        for start_ticks, preroll_s, data in decoded:
            start_sample, chunk = position_vocal_clip_audio(project, int(start_ticks), preroll_s, data, sample_rate)
            positioned.append((start_sample, chunk))
            length = max(length, start_sample + len(chunk))
        assembled = np.zeros((length, channels), dtype=np.float32)
        for start_sample, data in positioned:
            if data.shape[1] < channels:
                if data.shape[1] == 1:
                    data = data.repeat(channels, axis=1)
                else:
                    padding = np.zeros((len(data), channels - data.shape[1]), dtype=data.dtype)
                    data = np.concatenate([data, padding], axis=1)
            end = min(length, start_sample + len(data))
            if end > start_sample:
                assembled[start_sample:end] += data[:end - start_sample, :channels]
        peak = float(np.max(np.abs(assembled))) if assembled.size else 0.0
        if peak > 0.98:
            assembled *= 0.98 / peak
        wav.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(wav), assembled, sample_rate, subtype="PCM_24")
        return sample_rate

    @staticmethod
    def _default_premade_voice_for_track(track: Track) -> VoiceProfile | None:
        profiles = premade_voice_profiles()
        if not profiles:
            return None
        for profile in profiles:
            if profile.id == DEFAULT_PREMADE_VOICE_ID:
                return profile
        return profiles[0]

    @classmethod
    def _resolve_single_vocal_reference(cls, track: Track) -> Track:
        if track.reference_voice_path and Path(track.reference_voice_path).exists():
            return track
        profiles = premade_voice_profiles()
        if track.voice_id:
            matched = next((profile for profile in profiles if profile.id == track.voice_id), None)
            if matched is not None:
                resolved = track.model_copy(deep=True)
                resolved.reference_voice_path = matched.path
                return resolved
            alias_id = LEGACY_PREMADE_VOICE_ALIASES.get(track.voice_id)
            if alias_id is not None:
                aliased = next((profile for profile in profiles if profile.id == alias_id), None)
                if aliased is not None:
                    resolved = track.model_copy(deep=True)
                    resolved.voice_id = aliased.id
                    resolved.reference_voice_path = aliased.path
                    return resolved
        if (not track.reference_voice_path or not Path(track.reference_voice_path).exists()) and (
            not track.voice_id or track.voice_id == "zero-shot-reference"
        ):
            demo = cls._default_premade_voice_for_track(track)
            if demo is not None:
                resolved = track.model_copy(deep=True)
                resolved.voice_id = demo.id
                resolved.reference_voice_path = demo.path
                return resolved
        return track

    @classmethod
    def _with_resolved_vocal_reference(cls, track: Track) -> Track:
        """Resolve an effective built-in demo voice when no reference was chosen, without altering saved track identity."""
        resolved = cls._resolve_single_vocal_reference(track)
        if not track.unison_enabled:
            return resolved
        if resolved is track:
            resolved = track.model_copy(deep=True)
        for voice in resolved.unison_voices:
            probe = resolved.model_copy(deep=True)
            probe.unison_enabled = False
            probe.unison_voices = []
            probe.voice_id = voice.voice_id
            probe.reference_voice_path = voice.reference_voice_path
            resolved_voice = cls._resolve_single_vocal_reference(probe)
            voice.voice_id = resolved_voice.voice_id
            voice.reference_voice_path = resolved_voice.reference_voice_path
        return resolved

    @staticmethod
    def _hash_reference_file(raw: str) -> dict[str, Any]:
        path = Path(raw)
        if not path.exists():
            return {"path": raw, "missing": True}
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return {"path": raw, "sha256": digest.hexdigest()}

    def _vocal_reference_cache_token(self, track: Track) -> str:
        """Hash resolved engine/voicebank/vocoder/model identity and reference audio content."""
        resolved = self._with_resolved_vocal_reference(track)
        engine_kind, resolved_vb_id = self._resolve_track_vocal_engine(resolved)
        engine_obj = self.diffsinger_engine if engine_kind == "diffsinger" else self.vocal_engine
        model_identity: dict[str, Any] = {
            "engine_kind": engine_kind,
            "vocal_engine_name": self.vocal_engine_name,
            "engine_class": type(engine_obj).__name__,
            "fixture_mode": bool(self.fixture_mode),
        }
        for attr in ("model_dir", "model_name", "preset", "checkpoint_dir", "engine_version"):
            val = getattr(engine_obj, attr, None)
            if val is not None and val != "":
                model_identity[attr] = str(val)

        if engine_kind == "diffsinger":
            lib = getattr(self.diffsinger_engine, "library", None) or self.diffsinger_library
            lang_hint = str(getattr(resolved, "diffsinger_language", "") or resolved.language or "").strip()
            requested_vb = str(resolved_vb_id or getattr(resolved, "diffsinger_voicebank_id", "") or "").strip()
            requested_voc = str(getattr(resolved, "diffsinger_vocoder_id", "") or "").strip()

            def _ds_layer_identity(vb_id_hint: str) -> dict[str, Any]:
                entry: dict[str, Any] = {
                    "requested_voicebank_id": vb_id_hint,
                    "requested_vocoder_id": requested_voc,
                }
                try:
                    vb = lib.select_voicebank(voicebank_id=vb_id_hint, language=lang_hint)
                    entry["voicebank_id"] = vb.id
                    entry["voicebank_root"] = str(vb.root_dir)
                    try:
                        voc = lib.resolve_vocoder_for_voicebank(vb, vocoder_id=requested_voc)
                        entry["vocoder_id"] = voc.id
                        entry["vocoder_root"] = str(voc.root_dir)
                    except (ValueError, KeyError, OSError):
                        pass
                except (ValueError, KeyError, OSError):
                    pass
                return entry

            model_identity["diffsinger"] = {
                "base": _ds_layer_identity(requested_vb),
                "steps": int(getattr(resolved, "diffsinger_steps", 20) or 20),
                "depth": float(getattr(resolved, "diffsinger_depth", 1.0) if getattr(resolved, "diffsinger_depth", None) is not None else 1.0),
                "quality": str(getattr(resolved, "diffsinger_quality", "") or ""),
                "language": lang_hint,
                "speaker_mix": dict(sorted((getattr(resolved, "diffsinger_speaker_mix", None) or {}).items())),
                "unison": [
                    {
                        "voice_id": voice.voice_id,
                        "gain": float(voice.gain),
                        "layer": _ds_layer_identity(self._resolve_diffsinger_unison_voicebank(resolved, voice)),
                    }
                    for voice in (resolved.unison_voices if resolved.unison_enabled else [])
                ],
            }
        else:
            model_identity["soulx"] = {
                "voice_id": str(resolved.voice_id or ""),
                "unison": [
                    {
                        "voice_id": str(voice.voice_id or ""),
                        "gain": float(voice.gain),
                        "reference": self._hash_reference_file(voice.reference_voice_path) if voice.reference_voice_path else None,
                    }
                    for voice in (resolved.unison_voices if resolved.unison_enabled else [])
                ],
            }

        paths: list[str] = []
        if resolved.reference_voice_path:
            paths.append(resolved.reference_voice_path)
        if resolved.unison_enabled:
            paths.extend(voice.reference_voice_path for voice in resolved.unison_voices if voice.reference_voice_path)
        ref_files = [self._hash_reference_file(raw) for raw in paths]
        payload = {"identity": model_identity, "files": ref_files}
        return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    async def _render_vocal_clip_cached(
        self,
        job_id: str,
        project: Project,
        spec: VocalClipRenderSpec,
        cache_dir: Path,
        outdir: Path,
        progress,
    ) -> tuple[Path, bool, list[str], int, int, bool, float, dict]:
        """Render one clip-local input or reuse its content-addressed postprocessed cache."""
        cache_dir.mkdir(parents=True, exist_ok=True)
        synth_track = self._with_resolved_vocal_reference(spec.track)
        engine_kind, _ = self._resolve_track_vocal_engine(synth_track)
        requested_preroll = (
            vocal_clip_render_preroll_seconds(project, spec)
            if (engine_kind != "diffsinger" and self._vocal_engine_supports_preroll())
            else 0.0
        )
        preroll_ms = int(round(requested_preroll * 1000.0))
        engine_cache_tag = "diffsinger" if engine_kind == "diffsinger" else self.vocal_engine_name
        reference_token = self._vocal_reference_cache_token(synth_track)
        cache_key = hashlib.sha256(
            f"vocal-clip-v4:{engine_cache_tag}:pr{preroll_ms}:{spec.fingerprint}:{reference_token}".encode()
        ).hexdigest()[:32]
        cache_path = cache_dir / f"vocal-clip-v4-{cache_key}.wav"
        metadata_path = cache_dir / f"vocal-clip-v4-{cache_key}.json"
        if cache_path.exists() and metadata_path.exists():
            try:
                metadata = json.loads(read_text_shared(metadata_path, encoding="utf-8"))
                breath_applied_count = int(metadata.get("breath_applied") or 0)
                cached_preroll = float(metadata.get("preroll_seconds") or 0.0)
                cached_meta = {
                    "engine_kind": str(metadata.get("engine_kind") or engine_kind),
                    "engine_name": str(metadata.get("engine_name") or engine_cache_tag),
                    "expression_mode": str(metadata.get("expression_mode") or "post_render_dsp"),
                    "neural_channels": list(metadata.get("neural_channels") or []),
                    "predicted_times": list(metadata.get("predicted_times") or []),
                    "predicted_f0_hz": list(metadata.get("predicted_f0_hz") or []),
                    "stage_timings_ms": dict(metadata.get("stage_timings_ms") or {}),
                }
                return (
                    cache_path,
                    True,
                    list(metadata.get("applied_lanes") or []),
                    breath_applied_count,
                    int(metadata.get("breath_skipped") or 0),
                    bool(metadata.get("breath_donor_available") or breath_applied_count),
                    cached_preroll,
                    cached_meta,
                )
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
                pass
        temporary_render = outdir / f"vocal_clip_{spec.clip.id}_{spec.fingerprint[:10]}.wav"
        synth_meta = await self._render_vocal_source(
            job_id,
            spec.project,
            synth_track,
            temporary_render,
            progress=progress,
            continuation_seed=spec.continuation_seed,
            keep_preroll_s=requested_preroll,
        )
        self.raise_if_cancelled(job_id)
        audio, sample_rate = await asyncio.to_thread(read_audio, temporary_render)
        if progress:
            progress(0.86, "applying expression and breath post-processing")
        skip_channels = set(synth_meta.get("neural_channels") or [])
        preroll_samples = int(round(requested_preroll * sample_rate)) if requested_preroll > 0.0 else 0
        if preroll_samples > 0 and len(audio) > preroll_samples:
            preroll_head = np.array(audio[:preroll_samples], dtype=np.float32, copy=True)
            body = audio[preroll_samples:]
            processed_body, applied_lanes, breath_result = await self._postprocess_vocal_audio(
                spec.project,
                synth_track,
                body,
                sample_rate,
                temporary_render,
                write_output=False,
                skip_dsp_channels=skip_channels,
            )
            if applied_lanes or breath_result.applied:
                if preroll_head.ndim == 1 and processed_body.ndim == 2:
                    preroll_head = np.repeat(preroll_head[:, None], processed_body.shape[1], axis=1)
                elif preroll_head.ndim == 2 and processed_body.ndim == 1:
                    processed_body = processed_body[:, None]
                if preroll_head.ndim == 2 and processed_body.ndim == 2 and preroll_head.shape[1] != processed_body.shape[1]:
                    if preroll_head.shape[1] == 1:
                        preroll_head = np.repeat(preroll_head, processed_body.shape[1], axis=1)
                    else:
                        preroll_head = preroll_head[:, :processed_body.shape[1]]
                combined = np.concatenate([preroll_head, processed_body], axis=0)
                await asyncio.to_thread(sf.write, str(temporary_render), combined, sample_rate, subtype="PCM_24")
        else:
            audio, applied_lanes, breath_result = await self._postprocess_vocal_audio(
                spec.project,
                synth_track,
                audio,
                sample_rate,
                temporary_render,
                skip_dsp_channels=skip_channels,
            )
        temporary_cache = cache_path.with_name(f".{cache_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            await asyncio.to_thread(shutil.copyfile, temporary_render, temporary_cache)
            await asyncio.to_thread(atomic_replace, temporary_cache, cache_path)
        except BaseException:
            temporary_cache.unlink(missing_ok=True)
            raise
        breath_applied_count = int(breath_result.applied)
        clean_pred_pairs = [
            (float(t), float(f))
            for t, f in zip(
                synth_meta.get("predicted_times") or [],
                synth_meta.get("predicted_f0_hz") or [],
                strict=False,
            )
            if math.isfinite(float(t)) and math.isfinite(float(f))
        ]
        metadata = {
            "applied_lanes": applied_lanes,
            "breath_applied": breath_applied_count,
            "breath_skipped": len(breath_result.skipped),
            "breath_donor_available": bool(breath_result.donor_source),
            "preroll_seconds": requested_preroll,
            "engine_kind": synth_meta.get("engine_kind", engine_kind),
            "engine_name": synth_meta.get("engine_name", engine_cache_tag),
            "expression_mode": synth_meta.get("expression_mode", "post_render_dsp"),
            "neural_channels": list(synth_meta.get("neural_channels") or []),
            "predicted_times": [row[0] for row in clean_pred_pairs],
            "predicted_f0_hz": [row[1] for row in clean_pred_pairs],
            "stage_timings_ms": dict(synth_meta.get("stage_timings_ms") or {}),
        }
        await asyncio.to_thread(atomic_write_text, metadata_path, json.dumps(metadata, sort_keys=True, allow_nan=False))
        return cache_path, False, applied_lanes, breath_applied_count, len(breath_result.skipped), bool(breath_result.donor_source), requested_preroll, synth_meta

    async def _finalize_vocal_diagnostics(
        self,
        job: RenderJob,
        project: Project,
        render_track: Track,
        wav: Path,
        diagnostic: Path,
        f0_path: Path,
        acoustic_metrics_path: Path,
        provenance: str,
        *,
        publish_when_done: bool,
    ) -> None:
        if publish_when_done and self.cancellation_token(job.id).cancelled:
            return
        diag_t0 = time.perf_counter()
        try:
            audio, sr = await asyncio.to_thread(read_audio, wav)
            try:
                actual_f0 = await asyncio.to_thread(extract_f0, wav)
            except RuntimeError:
                actual_f0 = None
            acoustic_metrics = None
            resolved_metrics_path: Path | None = acoustic_metrics_path
            if actual_f0 is not None:
                await asyncio.to_thread(write_f0_json, f0_path, actual_f0[0], actual_f0[1])
                acoustic_metrics = await asyncio.to_thread(
                    rendered_vocal_acoustic_metrics,
                    project,
                    render_track.sorted_notes(),
                    actual_f0[0],
                    actual_f0[1],
                    render_track.automation.pitch_cents,
                )
                await asyncio.to_thread(write_acoustic_metrics, acoustic_metrics_path, acoustic_metrics)
            else:
                resolved_metrics_path = None
                if f0_path.exists():
                    f0_path.unlink()
            await asyncio.to_thread(
                write_diagnostic,
                diagnostic,
                project,
                render_track.sorted_notes(),
                audio,
                sr,
                actual_f0,
                provenance,
                render_track.automation.pitch_cents,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if publish_when_done:
                logger.warning("Background vocal diagnostics failed for job %s: %s", job.id, exc)
                return
            raise
        job.diagnostic_path = str(diagnostic)
        job.acoustic_metrics_path = str(resolved_metrics_path) if resolved_metrics_path is not None else None
        job.acoustic_metrics = acoustic_metrics
        self._record_stage_timing(job, "diagnostics_ms", (time.perf_counter() - diag_t0) * 1000.0)
        if publish_when_done:
            self._publish_job(job)

    async def run_vocal_render(self, job_id: str) -> RenderJob:
        job = self.jobs[job_id]
        job.status = RenderJobStatus.RUNNING
        job.message = f"rendering vocal with {self.vocal_engine_name}"
        job.progress = 0.05
        self._publish_job(job)
        job_t0 = time.perf_counter()
        try:
            project = await asyncio.to_thread(self.store.get, job.project_id)
            if not job.track_id:
                raise ValueError("vocal render requires track_id")
            track = project.track(job.track_id)
            render_track = track.model_copy(deep=True)
            render_track.notes = [note.model_copy(deep=True) for note in track.active_vocal_notes()]
            render_track.breaths = [breath.model_copy(deep=True) for breath in track.active_breaths()]
            render_track.automation = track.active_vocal_automation()
            # This deep-copied render input is already activation-filtered. Clearing
            # durable shell ownership prevents clip automation from being merged twice
            # while preserving note clip_id values for diagnostics/compatibility.
            render_track.vocal_clips = []
            if not render_track.notes:
                raise ValueError("vocal render requires at least one note in an active vocal clip")
            if not _has_singable_content(render_track.notes):
                raise ValueError("vocal render requires at least one note with lyrics or phonemes")
            outdir = self.output_dir(project.id, job.id)
            wav = outdir / "vocal.wav"
            diagnostic = outdir / "diagnostic.png"
            if wav.exists():
                latest_project = await asyncio.to_thread(self.store.get, project.id)
                try:
                    latest_track = latest_project.track(job.track_id)
                except KeyError:
                    latest_track = None
                if (
                    latest_track is not None
                    and latest_track.render_path == str(wav)
                    and latest_track.render_fingerprint == vocal_render_input_hash(latest_project, latest_track)
                ):
                    # Vocal integration is a single atomic project save. A matching render
                    # path plus fresh input fingerprint proves this exact output was already
                    # adopted for unchanged input, so recovery must not rerun SoulX.
                    self.raise_if_cancelled(job_id)
                    acoustic_metrics_path = outdir / "acoustic_metrics.json"
                    acoustic_metrics = None
                    if acoustic_metrics_path.exists():
                        acoustic_metrics = json.loads(read_text_shared(acoustic_metrics_path, encoding="utf-8"))
                    if not diagnostic.exists() or acoustic_metrics is None:
                        audio, sr = await asyncio.to_thread(read_audio, wav)
                        actual_f0 = None
                        try:
                            actual_f0 = await asyncio.to_thread(extract_f0, wav)
                        except RuntimeError:
                            actual_f0 = None
                        if actual_f0 is not None and acoustic_metrics is None:
                            acoustic_metrics = await asyncio.to_thread(
                                rendered_vocal_acoustic_metrics,
                                latest_project,
                                latest_track.active_vocal_notes(),
                                actual_f0[0],
                                actual_f0[1],
                                latest_track.active_vocal_automation().pitch_cents,
                            )
                            await asyncio.to_thread(write_acoustic_metrics, acoustic_metrics_path, acoustic_metrics)
                        if not diagnostic.exists():
                            provenance = "BDF_STUDIO_CI_SYNTH_FIXTURE=1 — ORCHESTRATION TEST AUDIO, NOT MODEL OUTPUT" if self.fixture_mode else self.vocal_engine_name
                            await asyncio.to_thread(write_diagnostic, diagnostic, latest_project, latest_track.active_vocal_notes(), audio, sr, actual_f0, provenance, latest_track.active_vocal_automation().pitch_cents)
                    self._report_job_progress(job_id, 0.92, "adopting existing recovered vocal render")
                    try:
                        recovered_clip_specs = build_vocal_clip_render_plan(latest_project, latest_track)
                    except ClipLocalRenderUnsupported:
                        recovered_clip_specs = None
                    if recovered_clip_specs is not None:
                        job.clip_progress = {spec.clip.id: 1.0 for spec in recovered_clip_specs}
                    job.output_path = str(wav)
                    job.diagnostic_path = str(diagnostic)
                    job.acoustic_metrics_path = str(acoustic_metrics_path) if acoustic_metrics_path.exists() else None
                    job.acoustic_metrics = acoustic_metrics
                    job.status = RenderJobStatus.COMPLETED
                    job.progress = 1.0
                    job.message = "completed; adopted existing recovered vocal render"
                    job.finished_at = time.time()
                    self._publish_job(job)
                    event_bus.publish("project_updated", {"project_id": job.project_id})
                    return job

            clip_specs = None
            clip_fallback_reason = ""
            try:
                clip_specs = build_vocal_clip_render_plan(project, track)
            except ClipLocalRenderUnsupported as exc:
                clip_fallback_reason = str(exc)

            applied_lanes: list[str] = []
            breath_applied = 0
            breath_skipped = 0
            breath_donor_available = False
            clip_entries: list[tuple[str, int, Path, str, float]] = []
            cache_hits = 0
            render_synth_meta: dict = {
                "engine_kind": "soulx",
                "engine_name": self.vocal_engine_name,
                "expression_mode": "post_render_dsp",
                "neural_channels": [],
            }
            all_pred_times: list[float] = []
            all_pred_f0: list[float] = []
            diffsinger_stage_totals: dict[str, float] = {}
            synth_t0 = time.perf_counter()
            if clip_specs is not None:
                cache_dir = self.render_root / project.id / "vocal_clip_cache"
                total = len(clip_specs)
                with self._state_lock:
                    job.clip_progress = {spec.clip.id: 0.0 for spec in clip_specs}
                self._publish_job(job)
                applied_lane_names: set[str] = set()
                for index, spec in enumerate(clip_specs):
                    self.raise_if_cancelled(job_id)
                    base = 0.06 + 0.68 * index / max(1, total)
                    span = 0.68 / max(1, total)
                    clip_progress = self._clip_progress_callback(job_id, spec.clip.id, base, span, f"vocal clip {index + 1}/{total}")

                    path, cache_hit, clip_lanes, clip_breaths, clip_breaths_skipped, clip_breath_donor, clip_preroll_s, clip_meta = await self._render_vocal_clip_cached(
                        job_id,
                        project,
                        spec,
                        cache_dir,
                        outdir,
                        clip_progress,
                    )
                    if clip_meta.get("engine_kind") == "diffsinger":
                        render_synth_meta = clip_meta
                        clip_offset_s = float(project.ticks_to_seconds(spec.clip.start_ticks))
                        all_pred_times.extend(clip_offset_s + float(t) for t in (clip_meta.get("predicted_times") or []))
                        all_pred_f0.extend(float(f) for f in (clip_meta.get("predicted_f0_hz") or []))
                        if not cache_hit:
                            for key, val in (clip_meta.get("stage_timings_ms") or {}).items():
                                diffsinger_stage_totals[key] = diffsinger_stage_totals.get(key, 0.0) + float(val)
                    cache_hits += 1 if cache_hit else 0
                    self._report_job_clip_progress(
                        job_id,
                        spec.clip.id,
                        1.0,
                        base + span,
                        f"vocal clip {index + 1}/{total}: {'cache reuse' if cache_hit else 'complete'}",
                    )
                    applied_lane_names.update(clip_lanes)
                    breath_applied += clip_breaths
                    breath_skipped += clip_breaths_skipped
                    breath_donor_available = breath_donor_available or clip_breath_donor
                    clip_entries.append((spec.clip.id, int(spec.clip.start_ticks), path, spec.fingerprint, clip_preroll_s))
                self._record_stage_timing(job, "synth_ms", (time.perf_counter() - synth_t0) * 1000.0)
                lane_order = ("Velocity", "Dynamic", "Air", "Energy", "Tension", "Falsetto")
                applied_lanes = [name for name in lane_order if name in applied_lane_names]
                assemble_t0 = time.perf_counter()
                self._report_job_progress(job_id, 0.82, f"assembling {total} clip-local vocal render(s)")
                await asyncio.to_thread(self._assemble_vocal_clip_timeline, project, clip_entries, wav)
                outside_breaths = breaths_outside_clip_render_spans(track, clip_specs)
                if outside_breaths:
                    self._report_job_progress(job_id, 0.84, "applying outside-shell breath overlays")
                    overlay_track = track.model_copy(deep=True)
                    overlay_track.breaths = outside_breaths
                    audio, sample_rate = await asyncio.to_thread(read_audio, wav)
                    required_end = max(
                        project.ticks_to_seconds(breath.start_ticks)
                        + project.tick_duration_seconds(breath.start_ticks, max(1, breath.duration_ticks))
                        for breath in outside_breaths
                    )
                    required_samples = int(np.ceil(required_end * sample_rate))
                    if required_samples > len(audio):
                        padding = required_samples - len(audio)
                        pad_shape = (padding, audio.shape[1]) if audio.ndim > 1 else (padding,)
                        audio = np.concatenate([audio, np.zeros(pad_shape, dtype=audio.dtype)], axis=0)
                    reference_audio, reference_sr = await asyncio.to_thread(
                        load_reference_audio,
                        self._with_resolved_vocal_reference(track).reference_voice_path,
                    )
                    audio, outside_breath_result = await asyncio.to_thread(
                        apply_breath_events,
                        audio,
                        sample_rate,
                        project,
                        overlay_track,
                        reference_audio,
                        reference_sr,
                    )
                    if outside_breath_result.applied:
                        await asyncio.to_thread(sf.write, str(wav), audio, sample_rate, subtype="PCM_24")
                    breath_applied += int(outside_breath_result.applied)
                    breath_skipped += len(outside_breath_result.skipped)
                    breath_donor_available = breath_donor_available or bool(outside_breath_result.donor_source)
                self._record_stage_timing(job, "timeline_assemble_ms", (time.perf_counter() - assemble_t0) * 1000.0)
            else:
                self._report_job_progress(job_id, 0.06, f"whole-track vocal render fallback: {clip_fallback_reason}")
                synth_render_track = self._with_resolved_vocal_reference(render_track)
                render_synth_meta = await self._render_vocal_source(job_id, project, synth_render_track, wav)
                self._record_stage_timing(job, "synth_ms", (time.perf_counter() - synth_t0) * 1000.0)
                for key, val in (render_synth_meta.get("stage_timings_ms") or {}).items():
                    diffsinger_stage_totals[key] = diffsinger_stage_totals.get(key, 0.0) + float(val)
                self.raise_if_cancelled(job_id)
                post_t0 = time.perf_counter()
                audio, sr = await asyncio.to_thread(read_audio, wav)
                self._report_job_progress(job_id, 0.84, "applying expression and breath post-processing")
                audio, applied_lanes, whole_breath_result = await self._postprocess_vocal_audio(
                    project,
                    synth_render_track,
                    audio,
                    sr,
                    wav,
                    skip_dsp_channels=set(render_synth_meta.get("neural_channels") or []),
                )
                self._record_stage_timing(job, "postprocess_ms", (time.perf_counter() - post_t0) * 1000.0)
                breath_applied = int(whole_breath_result.applied)
                breath_skipped = len(whole_breath_result.skipped)
                breath_donor_available = bool(whole_breath_result.donor_source)
                if render_synth_meta.get("predicted_times"):
                    all_pred_times = list(render_synth_meta.get("predicted_times") or [])
                    all_pred_f0 = list(render_synth_meta.get("predicted_f0_hz") or [])

            for key, val in diffsinger_stage_totals.items():
                self._record_stage_timing(job, f"diffsinger_{key}", val)

            self.raise_if_cancelled(job_id)
            f0_path = outdir / "f0.json"
            acoustic_metrics_path = outdir / "acoustic_metrics.json"
            pred_f0_path = outdir / "predicted_f0.json"
            if all_pred_times and all_pred_f0:
                await asyncio.to_thread(
                    write_f0_json,
                    pred_f0_path,
                    np.asarray(all_pred_times, dtype=np.float32),
                    np.asarray(all_pred_f0, dtype=np.float32),
                )
                job.predicted_f0_path = str(pred_f0_path)
            else:
                job.predicted_f0_path = None
            job.expression_mode = str(render_synth_meta.get("expression_mode") or "post_render_dsp")
            if render_synth_meta.get("engine_name"):
                job.engine = str(render_synth_meta["engine_name"])
            base_engine_label = (
                "BDF_STUDIO_CI_SYNTH_FIXTURE=1 — ORCHESTRATION TEST AUDIO, NOT MODEL OUTPUT"
                if self.fixture_mode and render_synth_meta.get("engine_kind") != "diffsinger"
                else str(render_synth_meta.get("engine_name") or self.vocal_engine_name)
            )
            provenance = base_engine_label
            neural_chans = list(render_synth_meta.get("neural_channels") or [])
            if neural_chans:
                provenance += f" + neural variance conditioning ({', '.join(neural_chans)})"
            if track.unison_enabled:
                provenance += f" + vocal Unison: {len(track.unison_voices)} independently rendered voice layer(s), BDF Studio bounded offset/spread mixing approximation (ACE internals undocumented)"
            if clip_specs is not None:
                provenance += f" + Clip-local vocal rendering: {len(clip_specs)} independent durable clip input(s), {cache_hits} cache reuse(s), assembled at arrangement positions; cross-clip/neural boundary internals remain undocumented"
            else:
                provenance += f" + Whole-track vocal rendering fallback: {clip_fallback_reason}"
            if breath_applied:
                provenance += " + Breath events real donor-noise overlays (post-render DSP, not neural conditioning)"
                if breath_skipped:
                    provenance += f"; {breath_skipped} out-of-range/too-short breath event(s) skipped"
            elif render_track.breaths:
                if breath_donor_available:
                    provenance += " + Breath events requested but all were out-of-range or too short; no synthetic noise inserted"
                else:
                    provenance += " + Breath events requested but no real donor noise was available; no synthetic noise inserted"
            if "Velocity" in applied_lanes:
                provenance += " + Note velocity post-render gain (not neural articulation conditioning)"
            if "Dynamic" in applied_lanes:
                provenance += " + Dynamic lane gain post-processing (not neural conditioning)"
            if "Air" in applied_lanes:
                provenance += " + Air lane high-frequency DSP (not neural conditioning)"
            if "Energy" in applied_lanes:
                provenance += " + Energy lane harmonic-density DSP (not neural conditioning)"
            if "Tension" in applied_lanes:
                provenance += " + Tension lane presence-band DSP (not neural conditioning)"
            if "Falsetto" in applied_lanes:
                provenance += " + Falsetto lane spectral-tilt DSP (not neural conditioning)"
            completed_fingerprint = vocal_render_input_hash(project, render_track)
            use_async_diag = self._use_async_diagnostics()
            self.raise_if_cancelled(job_id)
            save_t0 = time.perf_counter()
            adopted = False

            def _commit_vocal(latest_project: Project) -> Project:
                nonlocal adopted
                try:
                    latest_track = latest_project.track(job.track_id or "")
                except KeyError as exc:
                    raise RuntimeError("vocal track was deleted before render completion; output was not adopted") from exc
                if vocal_render_input_hash(latest_project, latest_track) != completed_fingerprint:
                    adopted = False
                    return latest_project
                adopted = True
                latest_track.render_path = str(wav)
                latest_track.render_revision += 1
                latest_track.render_fingerprint = completed_fingerprint
                latest_track.vocal_render_mode = "clip_local" if clip_specs is not None else "whole_track"
                if clip_specs is not None:
                    clip_outputs = {
                        clip_id: (str(path), fingerprint, preroll_s)
                        for clip_id, _start, path, fingerprint, preroll_s in clip_entries
                    }
                    for latest_clip in latest_track.vocal_clips or []:
                        output = clip_outputs.get(latest_clip.id)
                        if output is None:
                            continue
                        output_path, fingerprint, preroll_s = output
                        prev_preroll = float(getattr(latest_clip, "render_preroll_seconds", 0.0) or 0.0)
                        if latest_clip.render_path != output_path or latest_clip.render_fingerprint != fingerprint or abs(prev_preroll - preroll_s) > 1e-6:
                            latest_clip.render_revision += 1
                        latest_clip.render_path = output_path
                        latest_clip.render_fingerprint = fingerprint
                        latest_clip.render_preroll_seconds = preroll_s
                self.raise_if_cancelled(job_id)
                return latest_project

            latest_project, _ = await asyncio.to_thread(self._commit_project_mutation, project.id, _commit_vocal)
            self._record_stage_timing(job, "store_save_ms", (time.perf_counter() - save_t0) * 1000.0)
            if adopted and all_pred_times and all_pred_f0:
                finite_pred_pairs = [
                    (float(t), float(f))
                    for t, f in zip(all_pred_times, all_pred_f0, strict=False)
                    if math.isfinite(float(t)) and math.isfinite(float(f))
                ]
                if finite_pred_pairs:
                    track_pred_path = self._predicted_f0_path(project.id, track.id)
                    pred_midi = [
                        round(69.0 + 12.0 * math.log2(f / 440.0), 4) if f > 1.0 else 0.0
                        for _t, f in finite_pred_pairs
                    ]
                    await asyncio.to_thread(
                        atomic_write_text,
                        track_pred_path,
                        json.dumps(
                            {
                                "voicebank_id": render_synth_meta.get("voicebank_id", ""),
                                "times": [round(t, 5) for t, _f in finite_pred_pairs],
                                "f0_hz": [round(f, 3) for _t, f in finite_pred_pairs],
                                "pitch_midi": pred_midi,
                                "vocal_input_hash": completed_fingerprint,
                                "source": "diffsinger_pitch_onnx",
                            },
                            allow_nan=False,
                        ),
                    )
            if adopted and not use_async_diag:
                self._report_job_progress(job_id, 0.92, "writing acoustic diagnostic")
                await self._finalize_vocal_diagnostics(
                    job,
                    project,
                    render_track,
                    wav,
                    diagnostic,
                    f0_path,
                    acoustic_metrics_path,
                    provenance,
                    publish_when_done=False,
                )
            self._publish_project(latest_project)
            if not adopted:
                completed_message = "completed (stale render superseded by newer edits; output not adopted)"
            else:
                if applied_lanes and breath_applied:
                    completed_message = f"completed with {'/'.join(applied_lanes)} post-processing and {breath_applied} real-donor breath overlay(s)"
                elif applied_lanes:
                    completed_message = f"completed with {'/'.join(applied_lanes)} post-processing"
                elif breath_applied:
                    completed_message = f"completed with {breath_applied} real-donor breath overlay(s)"
                else:
                    completed_message = "completed"
                if not breath_applied and render_track.breaths:
                    if breath_donor_available:
                        completed_message += "; breath events out-of-range/too-short, no synthetic noise inserted"
                    else:
                        completed_message += "; breath donor unavailable, no synthetic noise inserted"
                if breath_applied and breath_skipped:
                    completed_message += f"; {breath_skipped} out-of-range/too-short breath event(s) skipped"
                if clip_specs is not None and (len(clip_specs) > 1 or cache_hits):
                    completed_message += f"; clip-local {len(clip_specs)} clip(s), {cache_hits} cache reuse(s)"
            with self._state_lock:
                job.output_path = str(wav) if adopted else None
                if not adopted:
                    job.predicted_f0_path = None
                if use_async_diag or not adopted:
                    job.diagnostic_path = None
                    job.acoustic_metrics_path = None
                    job.acoustic_metrics = None
                job.status = RenderJobStatus.COMPLETED
                job.progress = 1.0
                job.message = completed_message
                job.finished_at = time.time()
                self._dirty_job_ids.add(job.id)
            self._record_stage_timing(job, "total_audio_ready_ms", (time.perf_counter() - job_t0) * 1000.0)
            if adopted and use_async_diag:
                self._publish_job(job)
                self._spawn_background_diagnostic(
                    self._finalize_vocal_diagnostics(
                        job,
                        project.model_copy(deep=True),
                        render_track.model_copy(deep=True),
                        wav,
                        diagnostic,
                        f0_path,
                        acoustic_metrics_path,
                        provenance,
                        publish_when_done=True,
                    )
                )
                return job
            self._publish_job(job)
            return job
        except asyncio.CancelledError:
            self._cancel_job_on_task_cancel(job)
            raise
        except Exception as exc:
            self._record_job_exception(job, exc)
        self._publish_job(job)
        event_bus.publish("project_updated", {"project_id": job.project_id})
        return job

    async def run_instrument_render(self, job_id: str) -> RenderJob:
        """Render an AI instrument track through the optional open MIDI-DDSP backend."""
        job = self.jobs[job_id]
        job.status = RenderJobStatus.RUNNING
        job.message = "rendering instrument with MIDI-DDSP URMP"
        job.progress = 0.05
        self._publish_job(job)
        job_t0 = time.perf_counter()
        try:
            project = await asyncio.to_thread(self.store.get, job.project_id)
            if not job.track_id:
                raise ValueError("instrument render requires track_id")
            track = project.track(job.track_id)
            if track.type != TrackType.AI_INSTRUMENT:
                raise ValueError("instrument render requires an AI instrument track")
            outdir = self.output_dir(project.id, job.id)
            wav = outdir / "instrument.wav"
            fingerprint = instrument_render_input_hash(project, track)
            if wav.exists():
                latest_project = await asyncio.to_thread(self.store.get, project.id)
                try:
                    latest_track = latest_project.track(job.track_id)
                except KeyError:
                    latest_track = None
                if latest_track is not None and latest_track.render_path == str(wav) and latest_track.render_fingerprint == fingerprint:
                    self.raise_if_cancelled(job_id)
                    job.output_path = str(wav)
                    job.status = RenderJobStatus.COMPLETED
                    job.progress = 1.0
                    job.message = "completed; adopted existing recovered instrument render"
                    job.finished_at = time.time()
                    self._publish_job(job)
                    event_bus.publish("project_updated", {"project_id": job.project_id})
                    return job
            synth_t0 = time.perf_counter()
            if track.instrument_unison_enabled:
                validate_instrument_unison(track)
                layer_audios = []
                layer_sample_rates = []
                count = len(track.instrument_unison_layers)
                engine_progress = self._progress_callback(job_id)
                for index, layer in enumerate(track.instrument_unison_layers):
                    self.raise_if_cancelled(job_id)
                    layer_track = track.model_copy(deep=True)
                    layer_track.instrument_unison_enabled = False
                    layer_track.instrument_unison_layers = []
                    layer_track.instrument_name = layer.instrument_name
                    layer_track.midi_program = int(AI_INSTRUMENTS[layer.instrument_name]["program"])
                    layer_wav = outdir / f"instrument_unison_layer_{index + 1}.wav"
                    base = 0.08 + 0.68 * index / max(1, count)
                    span = 0.68 / max(1, count)

                    def layer_progress(progress: float, message: str, *, layer_index=index, base_progress=base, progress_span=span) -> None:
                        engine_progress(base_progress + max(0.0, min(1.0, progress)) * progress_span, f"instrument unison layer {layer_index + 1}/{count}: {message}")

                    await asyncio.to_thread(
                        self.instrument_engine.render_track,
                        project,
                        layer_track,
                        layer_wav,
                        self.cancellation_token(job_id),
                        layer_progress,
                    )
                    audio, layer_sr = await asyncio.to_thread(read_audio, layer_wav)
                    layer_audios.append(audio)
                    layer_sample_rates.append(layer_sr)
                mixed, mixed_sr = await asyncio.to_thread(
                    mix_unison_layers,
                    layer_audios,
                    layer_sample_rates,
                    [layer.gain for layer in track.instrument_unison_layers],
                    track.instrument_unison_offset_ms,
                    track.instrument_unison_spread,
                )
                wav.parent.mkdir(parents=True, exist_ok=True)
                await asyncio.to_thread(sf.write, str(wav), mixed, mixed_sr, subtype="PCM_24")
            else:
                await asyncio.to_thread(
                    self.instrument_engine.render_track,
                    project,
                    track,
                    wav,
                    self.cancellation_token(job_id),
                    self._progress_callback(job_id),
                )
            self._record_stage_timing(job, "synth_ms", (time.perf_counter() - synth_t0) * 1000.0)
            self.raise_if_cancelled(job_id)
            audio, sample_rate = await asyncio.to_thread(read_audio, wav)
            if not len(audio) or float(np.max(np.abs(audio))) < 1e-8:
                raise RuntimeError("MIDI-DDSP output is empty or silent")
            save_t0 = time.perf_counter()

            adopted = False

            def _commit_instrument(latest_project: Project) -> Project:
                nonlocal adopted
                try:
                    latest_track = latest_project.track(job.track_id or "")
                except KeyError as exc:
                    raise RuntimeError("AI instrument track was deleted before render completion; output was not adopted") from exc
                if instrument_render_input_hash(latest_project, latest_track) != fingerprint:
                    adopted = False
                    return latest_project
                adopted = True
                latest_track.render_path = str(wav)
                latest_track.render_revision += 1
                latest_track.render_fingerprint = fingerprint
                self.raise_if_cancelled(job_id)
                return latest_project

            latest_project, _ = await asyncio.to_thread(self._commit_project_mutation, project.id, _commit_instrument)
            self._record_stage_timing(job, "store_save_ms", (time.perf_counter() - save_t0) * 1000.0)
            self._record_stage_timing(job, "total_audio_ready_ms", (time.perf_counter() - job_t0) * 1000.0)
            self._publish_project(latest_project)
            with self._state_lock:
                job.output_path = str(wav) if adopted else None
                job.status = RenderJobStatus.COMPLETED
                job.progress = 1.0
                if not adopted:
                    job.message = "completed (stale render superseded by newer edits; output not adopted)"
                elif track.instrument_unison_enabled:
                    job.message = f"completed with MIDI-DDSP URMP {len(track.instrument_unison_layers)}-layer instrument unison ({sample_rate}Hz model audio)"
                else:
                    job.message = f"completed with MIDI-DDSP URMP {track.instrument_name} ({sample_rate}Hz model audio)"
                job.finished_at = time.time()
                self._dirty_job_ids.add(job.id)
            self._publish_job(job)
            return job
        except asyncio.CancelledError:
            self._cancel_job_on_task_cancel(job)
            raise
        except Exception as exc:
            self._record_job_exception(job, exc)
        self._publish_job(job)
        event_bus.publish("project_updated", {"project_id": job.project_id})
        return job

    def _validate_music_enhancement_request(self, start_s: float, end_s: float, caption: str, lyrics: str, consistency: float | None) -> None:
        """Validate enhancement inputs before writing any durable mixture."""
        if not math.isfinite(float(start_s)) or not math.isfinite(float(end_s)):
            raise ValueError("music enhancement selection start and end must be finite seconds")
        if start_s < 0:
            raise ValueError("music enhancement selection start must be nonnegative")
        if end_s <= start_s:
            raise ValueError("music enhancement selection end must be greater than start")
        if float(end_s) - float(start_s) > ADD_LAYER_MAX_CONTEXT_SECONDS:
            raise ValueError("music enhancement selection exceeds the ACE-Step 600-second source limit")
        if not caption.strip():
            raise ValueError("music enhancement requires a non-empty target-style caption")
        if consistency is not None and (not math.isfinite(float(consistency)) or not 0.0 <= float(consistency) <= 1.0):
            raise ValueError("music enhancement consistency must be between 0.0 and 1.0")
        if len(lyrics or "") > 4096:
            raise ValueError("music enhancement lyrics must be at most 4096 characters")

    def analyze_music_enhancement_selection(self, project_id: str, start_s: float, end_s: float) -> dict:
        """Render the exact selection mixture and report the BPM/key that generation would inject.

        This read-only preview powers truthful panel display before spending GPU
        time. The mixture is written to a temporary file and discarded; generation
        re-renders its own immutable input so project drift can never make the
        previewed conditioning silently authoritative.
        """
        if not math.isfinite(float(start_s)) or not math.isfinite(float(end_s)) or float(start_s) < 0 or float(end_s) <= float(start_s):
            raise ValueError("music enhancement analysis requires a finite nonnegative selection")
        project = self.store.get(project_id)
        start_ticks = project.seconds_to_ticks(float(start_s))
        end_ticks = project.seconds_to_ticks(float(end_s))
        token = hashlib.sha256(f"analyze:{project_id}:{time.time_ns()}:{uuid.uuid4().hex}".encode()).hexdigest()[:16]
        mixture = self._project_dir(project_id) / "music_enhance_inputs" / f"probe-{token}.wav"
        try:
            render_master_range_input(project, mixture, start_ticks, end_ticks)
            return self._enhancement_conditioning(project, mixture, start_ticks, key_override="")
        finally:
            mixture.unlink(missing_ok=True)

    def _enhancement_conditioning(self, project, mixture: Path, start_ticks: int, key_override: str) -> dict:
        """Derive exact project BPM and chroma-estimated key for one rendered mixture."""
        bpm = int(round(project.bpm_at(start_ticks)))
        normalized_override = valid_user_keyscale(key_override) if str(key_override or "").strip() else ""
        if normalized_override:
            return {"bpm": bpm, "key": normalized_override, "key_confidence": 1.0, "key_source": "user"}
        try:
            estimate = detect_audio_key(mixture)
        except Exception:
            # Detection failure must never block enhancement: the mixture itself is
            # already validated audible, so harmonic analysis failure simply means
            # no key is injected rather than a fabricated one.
            return {"bpm": bpm, "key": "", "key_confidence": 0.0, "key_source": ""}
        return {
            "bpm": bpm,
            "key": estimate.keyscale,
            "key_confidence": float(estimate.confidence) if estimate.keyscale else 0.0,
            "key_source": "detected" if estimate.keyscale else "",
        }

    def prepare_music_enhancement_input(self, project_id: str, start_s: float, end_s: float, caption: str, lyrics: str = "", consistency: float | None = None, key_override: str = "") -> tuple[Path, int, dict, dict]:
        """Render and validate an exact immutable master-selection mixture."""
        self._validate_music_enhancement_request(start_s, end_s, caption, lyrics, consistency)
        project = self.store.get(project_id)
        start_ticks = project.seconds_to_ticks(float(start_s))
        end_ticks = project.seconds_to_ticks(float(end_s))
        token = hashlib.sha256(f"{project_id}:{time.time_ns()}:{uuid.uuid4().hex}".encode()).hexdigest()[:16]
        mixture = self._project_dir(project_id) / "music_enhance_inputs" / f"{token}.wav"
        try:
            render_master_range_input(project, mixture, start_ticks, end_ticks)
            conditioning = self._enhancement_conditioning(project, mixture, start_ticks, key_override)
            snapshot = snapshot_contributing_sources(project, start_ticks, end_ticks)
            return mixture, start_ticks, conditioning, snapshot
        except Exception:
            mixture.unlink(missing_ok=True)
            raise

    def _resolve_music_backend(self, mode: RenderMode, requested: str = "auto") -> str:
        if mode not in {RenderMode.TEXT2MUSIC, RenderMode.COVER, RenderMode.MUSIC_ENHANCE}:
            return "acestep"
        req = str(requested or "auto").strip().lower()
        if req == "flash":
            return "flash"
        if req == "acestep" or self.fixture_mode:
            return "acestep"
        if self.flash_client.discover(force=False):
            return "flash"
        return "acestep"

    def _create_music_enhancement_job_from_input(self, project_id: str, start_s: float, end_s: float, caption: str, lyrics: str, consistency: float | None, mixture: Path, start_ticks: int, conditioning: dict | None = None, snapshot: dict | None = None, music_backend: str = "auto") -> RenderJob:
        """Create a durable enhancement job for an already rendered mixture."""
        try:
            return self.create_job(
                project_id,
                RenderMode.MUSIC_ENHANCE,
                source_audio=str(mixture),
                caption=caption,
                lyrics=lyrics,
                start_s=float(start_s),
                end_s=float(end_s),
                arrangement_start_ticks=start_ticks,
                cover_strength=consistency,
                enhance_key=(conditioning or {}).get("key", ""),
                enhance_key_confidence=float((conditioning or {}).get("key_confidence", 0.0) or 0.0),
                enhance_key_source=(conditioning or {}).get("key_source", ""),
                enhance_bpm=int((conditioning or {}).get("bpm", 0) or 0),
                enhance_source_snapshot=snapshot or {},
                music_backend=music_backend,
            )
        except Exception:
            mixture.unlink(missing_ok=True)
            raise

    def create_music_enhancement_job(self, project_id: str, start_s: float, end_s: float, caption: str, lyrics: str = "", consistency: float | None = None, key_override: str = "", music_backend: str = "auto") -> RenderJob:
        """Prepare an exact master-selection mixture and create its durable enhancement job."""
        mixture, start_ticks, conditioning, snapshot = self.prepare_music_enhancement_input(project_id, start_s, end_s, caption, lyrics, consistency, key_override)
        return self._create_music_enhancement_job_from_input(project_id, start_s, end_s, caption, lyrics, consistency, mixture, start_ticks, conditioning, snapshot, music_backend=music_backend)

    async def create_music_enhancement_job_async(self, project_id: str, start_s: float, end_s: float, caption: str, lyrics: str = "", consistency: float | None = None, key_override: str = "", music_backend: str = "auto") -> RenderJob:
        """Prepare mixture and create its durable enhancement job off the event loop."""
        mixture, start_ticks, conditioning, snapshot = await asyncio.to_thread(self.prepare_music_enhancement_input, project_id, start_s, end_s, caption, lyrics, consistency, key_override)
        return await asyncio.to_thread(self._create_music_enhancement_job_from_input, project_id, start_s, end_s, caption, lyrics, consistency, mixture, start_ticks, conditioning, snapshot, music_backend=music_backend)

    async def run_music_generation(self, job_id: str, source_audio: str | None, caption: str, start_s: float = 0.0, end_s: float = -1.0) -> RenderJob:
        job = self.jobs[job_id]
        job.status = RenderJobStatus.RUNNING
        resolved_backend = self._resolve_music_backend(job.mode, job.music_backend)
        if resolved_backend == "flash":
            job.engine = "ACE Music v1 Flash"
        job.message = f"running {self.speech_engine_name if job.mode == RenderMode.SPEECH_GENERATE else job.engine}"
        job.progress = 0.05
        self._publish_job(job)
        job_t0 = time.perf_counter()
        try:
            source_audio = job.source_audio or source_audio
            caption = job.caption or caption
            project = await asyncio.to_thread(self.store.get, job.project_id)
            outdir = self.output_dir(project.id, job.id)
            wav = outdir / "accompaniment.wav"
            if job.mode != RenderMode.REPAINT and wav.exists():
                latest_project = await asyncio.to_thread(self.store.get, project.id)
                if job_created_clips(latest_project, job.id):
                    # Integration is atomic with project save. If a job-created clip already
                    # exists, the engine output was necessarily complete enough to integrate;
                    # recovery can adopt it instead of paying for another neural generation.
                    self.raise_if_cancelled(job_id)
                    audio, sr = await asyncio.to_thread(read_audio, wav)
                    diagnostic = outdir / "diagnostic.png"
                    self._report_job_progress(job_id, 0.92, "adopting existing recovered output")
                    await asyncio.to_thread(write_diagnostic, diagnostic, project, first_vocal_notes(project), audio, sr)
                    job.output_path = str(wav)
                    job.diagnostic_path = str(diagnostic)
                    job.status = RenderJobStatus.COMPLETED
                    job.progress = 1.0
                    job.message = "completed; adopted existing recovered output"
                    job.finished_at = time.time()
                    self._publish_job(job)
                    event_bus.publish("project_updated", {"project_id": job.project_id})
                    return job
            synth_t0 = time.perf_counter()
            repaint_source_snapshot: tuple[str, int, int | None] | None = None
            if job.mode == RenderMode.REPAINT:
                if not source_audio:
                    raise ValueError("repaint requires source_audio")
                if job.clip_id:
                    _, initial_repaint_clip = find_clip(project, job.clip_id)
                    if initial_repaint_clip is not None:
                        repaint_source_snapshot = (
                            str(initial_repaint_clip.path),
                            int(initial_repaint_clip.offset_ticks or 0),
                            initial_repaint_clip.duration_ticks,
                        )
                engine_start_s = job.source_start_s if job.source_start_s is not None else start_s
                engine_end_s = job.source_end_s if job.source_end_s is not None else end_s
                await asyncio.to_thread(self.music_engine.repaint, Path(source_audio), wav, engine_start_s, engine_end_s, caption, job.lyrics, float(job.repaint_strength if job.repaint_strength is not None else 0.5), cancellation=self.cancellation_token(job_id), progress=self._progress_callback(job_id))
                self.raise_if_cancelled(job_id)
            elif job.mode == RenderMode.SPEECH_GENERATE:
                if job.speech_rows:
                    storyboard_rows = [
                        SpeechStoryboardRow(
                            voice=str(row.get("voice") or job.speech_voice),
                            text=str(row.get("text") or ""),
                            speed=float(row.get("speed") or 1.0),
                            pitch=float(row.get("pitch") or 0.0),
                            pause_after_ms=float(row.get("pause_after_ms") or 0.0),
                        )
                        for row in job.speech_rows
                    ]
                    await asyncio.to_thread(
                        self.speech_engine.synthesize_storyboard,
                        wav,
                        storyboard_rows,
                        cancellation=self.cancellation_token(job_id),
                        progress=self._progress_callback(job_id),
                    )
                else:
                    await asyncio.to_thread(
                        self.speech_engine.synthesize,
                        wav,
                        caption,
                        job.speech_voice,
                        job.speech_speed,
                        cancellation=self.cancellation_token(job_id),
                        progress=self._progress_callback(job_id),
                    )
                self.raise_if_cancelled(job_id)
                await asyncio.to_thread(postprocess_generated_sound, wav, job.speech_pitch, job.speech_loudness)
            elif job.mode == RenderMode.SOUND_GENERATE:
                if job.source_audio:
                    await asyncio.to_thread(
                        self.music_engine.cover_generate,
                        Path(job.source_audio),
                        wav,
                        caption,
                        cover_strength=1.0,
                        lyrics="",
                        cover_noise_strength=0.5,
                        cancellation=self.cancellation_token(job_id),
                        progress=self._progress_callback(job_id),
                    )
                else:
                    duration_seconds = float(job.duration_seconds or 0.0)
                    if duration_seconds <= 0:
                        raise ValueError("sound generation requires a positive selection duration")
                    engine_seconds = duration_seconds + (float(job.sound_loop_crossfade_ms) / 1000.0 if job.sound_loop_ready else 0.0)
                    await asyncio.to_thread(self.music_engine.text_to_music, wav, caption, engine_seconds, project.bpm, "[Instrumental]", cancellation=self.cancellation_token(job_id), progress=self._progress_callback(job_id))
                self.raise_if_cancelled(job_id)
                if job.sound_loop_ready:
                    loop_seconds = float(job.duration_seconds or 0.0)
                    extended_seconds = loop_seconds + float(job.sound_loop_crossfade_ms) / 1000.0
                    await asyncio.to_thread(postprocess_generated_sound, wav, job.sound_pitch_shift, job.sound_loudness, extended_seconds)
                    await asyncio.to_thread(_fold_loop_ready_crossfade, wav, loop_seconds, float(job.sound_loop_crossfade_ms))
                else:
                    await asyncio.to_thread(postprocess_generated_sound, wav, job.sound_pitch_shift, job.sound_loudness, float(job.duration_seconds or 0.0))
            elif job.mode == RenderMode.TEXT2MUSIC:
                duration_seconds = float(job.duration_seconds or 0.0)
                if duration_seconds <= 0:
                    raise ValueError("text2music requires a positive duration")
                if resolved_backend == "flash":
                    await asyncio.to_thread(
                        generate_flash_audio_file,
                        self.flash_client,
                        wav,
                        caption=caption,
                        lyrics=job.lyrics or "[Instrumental]",
                        duration=duration_seconds,
                        bpm=project.bpm,
                        keyscale=None,
                        vram=vram_manager,
                        cancellation=self.cancellation_token(job_id),
                        progress=self._progress_callback(job_id),
                    )
                    await asyncio.to_thread(fit_wav_to_duration, wav, duration_seconds)
                else:
                    await asyncio.to_thread(self.music_engine.text_to_music, wav, caption, duration_seconds, project.bpm, job.lyrics or "[Instrumental]", cancellation=self.cancellation_token(job_id), progress=self._progress_callback(job_id))
                self.raise_if_cancelled(job_id)
            else:
                if not source_audio:
                    raise ValueError("source-conditioned music generation requires source_audio")
                if job.mode == RenderMode.ADD_LAYER:
                    engine_source = Path(source_audio)
                    source_info = await asyncio.to_thread(sf.info, str(engine_source))
                    source_duration_s = source_info.frames / float(source_info.samplerate)
                else:
                    engine_source, source_duration_s = await asyncio.to_thread(
                        prepare_source_segment_input,
                        Path(source_audio),
                        outdir,
                        job.source_start_s,
                        job.source_end_s,
                    )
                if job.mode in {RenderMode.COVER, RenderMode.MUSIC_ENHANCE}:
                    strength = float(job.cover_strength if job.cover_strength is not None else 1.0)
                    if resolved_backend == "flash":
                        score_abc: str | None = None
                        abc_payload: dict | None = None
                        cover_non_vocal_track = False
                        if job.mode == RenderMode.COVER and job.track_id:
                            try:
                                cover_non_vocal_track = project.track(job.track_id).type != TrackType.VOCAL
                            except KeyError:
                                cover_non_vocal_track = False
                        if not cover_non_vocal_track:
                            start_ticks = max(0, int(job.arrangement_start_ticks or 0))
                            abc_source_project = project
                            abc_track_id: str | None = None
                            if job.mode == RenderMode.COVER and job.track_id:
                                try:
                                    if project.track(job.track_id).type == TrackType.VOCAL:
                                        abc_track_id = job.track_id
                                except KeyError:
                                    abc_track_id = None
                            if (
                                job.mode == RenderMode.MUSIC_ENHANCE
                                or start_ticks > 0
                                or (job.source_start_s is not None and job.source_end_s is not None)
                            ):
                                end_ticks = start_ticks + max(
                                    1,
                                    project.seconds_to_ticks_from(start_ticks, source_duration_s),
                                )
                                sliced_project = slice_project_score_range(
                                    project,
                                    start_ticks,
                                    end_ticks,
                                    track_ids=[abc_track_id] if abc_track_id else None,
                                )
                                rebased_chords: list[ChordEvent] = []
                                for c_start, c_dur, chord in expanded_chord_events(project):
                                    overlap_start = max(start_ticks, int(c_start))
                                    overlap_end = min(end_ticks, int(c_start) + int(c_dur))
                                    if overlap_end <= overlap_start:
                                        continue
                                    c_copy = chord.model_copy(deep=True)
                                    c_copy.id = new_id("chord")
                                    c_copy.start_ticks = overlap_start - start_ticks
                                    c_copy.duration_ticks = overlap_end - overlap_start
                                    rebased_chords.append(c_copy)
                                if rebased_chords:
                                    sliced_project.chord_track.clips = [
                                        ChordClip(
                                            start_ticks=0,
                                            duration_ticks=end_ticks - start_ticks,
                                            chords=rebased_chords,
                                        )
                                    ]
                                abc_source_project = sliced_project
                                if abc_track_id and not any(t.id == abc_track_id for t in sliced_project.tracks):
                                    abc_track_id = None
                            try:
                                abc_payload = await asyncio.to_thread(
                                    project_to_abc,
                                    abc_source_project,
                                    track_id=abc_track_id,
                                    include_chords=True,
                                    include_ins=False,
                                )
                                score_abc = str(abc_payload.get("abc") or "").strip() or None
                            except ValueError:
                                score_abc = None
                        flash_bpm = float(job.enhance_bpm) if job.mode == RenderMode.MUSIC_ENHANCE and job.enhance_bpm else float(project.bpm)
                        flash_key = str(job.enhance_key or "") if job.mode == RenderMode.MUSIC_ENHANCE else str((abc_payload or {}).get("keyscale") or "")
                        await asyncio.to_thread(
                            generate_flash_audio_file,
                            self.flash_client,
                            wav,
                            caption=caption,
                            lyrics=job.lyrics or "",
                            score=score_abc,
                            duration=source_duration_s,
                            bpm=flash_bpm,
                            keyscale=flash_key,
                            vram=vram_manager,
                            cancellation=self.cancellation_token(job_id),
                            progress=self._progress_callback(job_id),
                        )
                        await asyncio.to_thread(fit_wav_to_duration, wav, source_duration_s)
                    else:
                        await asyncio.to_thread(
                            self.music_engine.cover_generate,
                            engine_source,
                            wav,
                            caption,
                            cover_strength=1.0 if job.mode == RenderMode.MUSIC_ENHANCE else strength,
                            lyrics=job.lyrics,
                            cover_noise_strength=strength if job.mode == RenderMode.MUSIC_ENHANCE else 0.0,
                            bpm=int(job.enhance_bpm) if job.mode == RenderMode.MUSIC_ENHANCE and job.enhance_bpm else None,
                            keyscale=str(job.enhance_key or "") if job.mode == RenderMode.MUSIC_ENHANCE else "",
                            cancellation=self.cancellation_token(job_id),
                            progress=self._progress_callback(job_id),
                        )
                elif job.mode in {RenderMode.INSTRUMENT_LAYER, RenderMode.ADD_LAYER}:
                    repaint_start = job.start_s if job.mode == RenderMode.ADD_LAYER and job.use_full_project_context else None
                    repaint_end = job.end_s if job.mode == RenderMode.ADD_LAYER and job.use_full_project_context else None
                    await asyncio.to_thread(
                        self.music_engine.instrument_layer,
                        engine_source,
                        wav,
                        job.music_track,
                        caption,
                        source_duration_s,
                        project.bpm,
                        lyrics=job.lyrics,
                        custom_instrument=job.custom_instrument or None,
                        repaint_start_s=repaint_start,
                        repaint_end_s=repaint_end,
                        cancellation=self.cancellation_token(job_id),
                        progress=self._progress_callback(job_id),
                    )
                elif job.mode == RenderMode.EXTRACT_STEM:
                    await asyncio.to_thread(self.music_engine.extract_stem, engine_source, wav, job.music_track, cancellation=self.cancellation_token(job_id), progress=self._progress_callback(job_id))
                else:
                    await asyncio.to_thread(self.music_engine.vocal_to_bgm, engine_source, wav, caption, source_duration_s, project.bpm, cancellation=self.cancellation_token(job_id), progress=self._progress_callback(job_id), track_classes=job.music_track_classes or None)
                self.raise_if_cancelled(job_id)
            if job.mode == RenderMode.ADD_LAYER and job.use_full_project_context:
                self._report_job_progress(job_id, 0.80, "cropping generated layer to the exact selection")
                await asyncio.to_thread(crop_audio_file_to_range, wav, float(job.start_s or 0.0), float(job.end_s or 0.0))
                self.raise_if_cancelled(job_id)
            self._record_stage_timing(job, "synth_ms", (time.perf_counter() - synth_t0) * 1000.0)
            audio, sr = await asyncio.to_thread(read_audio, wav)
            if job.mode in {RenderMode.ADD_LAYER, RenderMode.MUSIC_ENHANCE}:
                # Candidates/enhancement versions are durable preview artifacts only.
                # Explicit commit is the sole user-controlled project mutation.
                diagnostic = outdir / "diagnostic.png"
                notes = first_vocal_notes(project)
                self.raise_if_cancelled(job_id)
                completed_msg = "completed; uncommitted candidate" if job.mode == RenderMode.ADD_LAYER else "completed; uncommitted enhancement"
                diag_fn = partial(write_diagnostic, diagnostic, project.model_copy(deep=True), list(notes), audio, sr)
                use_async_diag = self._use_async_diagnostics()
                with self._state_lock:
                    job.output_path = str(wav)
                    if use_async_diag:
                        job.diagnostic_path = None
                        job.status = RenderJobStatus.COMPLETED
                        job.progress = 1.0
                        job.message = completed_msg
                        job.finished_at = time.time()
                    self._dirty_job_ids.add(job.id)
                if use_async_diag:
                    self._record_stage_timing(job, "total_audio_ready_ms", (time.perf_counter() - job_t0) * 1000.0)
                    self._publish_job(job)
                    event_bus.publish("project_updated", {"project_id": job.project_id})
                    self._spawn_background_diagnostic(self._run_simple_diagnostic_bg(job, diagnostic, diag_fn))
                    return job
                diag_t0 = time.perf_counter()
                self._report_job_progress(job_id, 0.92, "writing acoustic diagnostic")
                await asyncio.to_thread(diag_fn)
                self._record_stage_timing(job, "diagnostics_ms", (time.perf_counter() - diag_t0) * 1000.0)
                self.raise_if_cancelled(job_id)
                with self._state_lock:
                    job.diagnostic_path = str(diagnostic)
                    job.status = RenderJobStatus.COMPLETED
                    job.progress = 1.0
                    job.message = completed_msg
                    job.finished_at = time.time()
                    self._dirty_job_ids.add(job.id)
                self._record_stage_timing(job, "total_audio_ready_ms", (time.perf_counter() - job_t0) * 1000.0)
                self._publish_job(job)
                event_bus.publish("project_updated", {"project_id": job.project_id})
                return job
            self._report_job_progress(job_id, 0.84, "integrating accompaniment into arrangement")
            pre_analyzed_clip: AudioClip | None = None
            if job.mode != RenderMode.REPAINT:
                analysis_project = await asyncio.to_thread(self.store.get, project.id)
                already_present = bool(job_created_clips(analysis_project, job.id))
                if not already_present:
                    selection_anchored_layer = job.mode == RenderMode.INSTRUMENT_LAYER and job.end_s is not None and float(job.end_s) != -1.0
                    pre_start = (job.arrangement_start_ticks or 0) if selection_anchored_layer else job_completion_arrangement_start(analysis_project, job)
                    pre_dur = _safe_audio_duration_ticks(analysis_project, pre_start, wav, audio, sr)
                    if job.mode == RenderMode.TEXT2MUSIC:
                        clip_label = "Generated song" if (job.lyrics or "").strip() and job.lyrics.strip().lower() != "[instrumental]" else "Generated instrumental"
                    elif job.mode == RenderMode.INSTRUMENT_LAYER:
                        clip_label = job.music_track.replace("_", " ").title() + " layer"
                    elif job.mode == RenderMode.EXTRACT_STEM:
                        clip_label = job.music_track.replace("_", " ").title() + " stem"
                    elif job.mode == RenderMode.COVER:
                        clip_label = "Flash cover" if resolved_backend == "flash" else "ACE-Step cover"
                    elif job.mode == RenderMode.MUSIC_ENHANCE:
                        clip_label = "Enhanced selection"
                    elif job.mode == RenderMode.SOUND_GENERATE:
                        clip_label = "Generated sound"
                    elif job.mode == RenderMode.SPEECH_GENERATE:
                        clip_label = "Generated speech"
                    else:
                        clip_label = "Vocal2BGM"
                    pre_analyzed_clip = AudioClip(
                        path=str(wav),
                        start_ticks=pre_start,
                        duration_ticks=pre_dur,
                        label=clip_label,
                        created_by_job_id=job.id,
                    )
                    # First-use tempo analysis can JIT-compile librosa/numba; never hold the project lock during analysis.
                    await asyncio.to_thread(auto_analyze_clip_on_placement, analysis_project, pre_analyzed_clip)

            self.raise_if_cancelled(job_id)
            save_t0 = time.perf_counter()

            def _merge_music(completion_project: Project) -> Project:
                existing_parent = None
                existing_generated_clip = None
                if job.mode != RenderMode.REPAINT:
                    for candidate_track in completion_project.tracks:
                        for candidate_clip in candidate_track.clips:
                            if candidate_clip.created_by_job_id == job.id:
                                existing_parent = candidate_track
                                existing_generated_clip = candidate_clip
                                break
                        if existing_parent is not None:
                            break
                if existing_parent is not None:
                    accompaniment = existing_parent
                elif job.mode == RenderMode.INSTRUMENT_LAYER:
                    layer_name = job.music_track.replace("_", " ").title()
                    accompaniment = completion_project.add_track(
                        Track(name=f"ACE-Step {layer_name}", type=TrackType.ACCOMPANIMENT, color="#3a9bdc", created_by_job_id=job.id)
                    )
                elif job.mode == RenderMode.COVER:
                    cover_track_name = "Flash Cover" if resolved_backend == "flash" else "ACE-Step Cover"
                    accompaniment = completion_project.add_track(
                        Track(name=cover_track_name, type=TrackType.AUDIO, color="#e0699f", created_by_job_id=job.id)
                    )
                elif job.mode == RenderMode.MUSIC_ENHANCE:
                    accompaniment = completion_project.add_track(
                        Track(name="Music Enhancer", type=TrackType.AUDIO, color="#d88cff", created_by_job_id=job.id)
                    )
                elif job.mode == RenderMode.SOUND_GENERATE:
                    accompaniment = completion_project.add_track(
                        Track(name="Sound Generator", type=TrackType.AUDIO, color="#e5a44f", created_by_job_id=job.id)
                    )
                elif job.mode == RenderMode.SPEECH_GENERATE:
                    accompaniment = completion_project.add_track(
                        Track(name="Speech Generator", type=TrackType.AUDIO, color="#6cc7b8", created_by_job_id=job.id)
                    )
                elif job.mode == RenderMode.EXTRACT_STEM:
                    stem_name = job.music_track.replace("_", " ").title()
                    accompaniment = completion_project.add_track(
                        Track(name=f"Extracted {stem_name}", type=TrackType.AUDIO, color="#a876e0", created_by_job_id=job.id)
                    )
                else:
                    accompaniment = next((t for t in completion_project.tracks if t.type == TrackType.ACCOMPANIMENT), None)
                    if accompaniment is None:
                        bgm_track_name = "Flash BGM" if resolved_backend == "flash" else "ACE-Step BGM"
                        accompaniment = completion_project.add_track(
                            Track(name=bgm_track_name, type=TrackType.ACCOMPANIMENT, color="#2fb996", created_by_job_id=job.id)
                        )
                self.raise_if_cancelled(job_id)
                if job.mode == RenderMode.REPAINT:
                    repaint_parent, repaint_target = find_clip(completion_project, job.clip_id) if job.clip_id else (None, None)
                    if repaint_target is None or repaint_parent is None:
                        raise RuntimeError("repaint target clip was deleted before render completion; output was not adopted")
                    if repaint_source_snapshot is not None:
                        current_snapshot = (
                            str(repaint_target.path),
                            int(repaint_target.offset_ticks or 0),
                            repaint_target.duration_ticks,
                        )
                        if current_snapshot != repaint_source_snapshot:
                            raise RuntimeError("repaint target clip was modified during rendering; output was not adopted")
                    repaint_target.path = str(wav)
                    repaint_target.label = "Repaint"
                    repaint_target.updated_by_job_id = job.id
                    repaint_parent.render_path = str(wav)
                    repaint_parent.render_revision += 1
                else:
                    if existing_generated_clip is None and pre_analyzed_clip is not None:
                        selection_anchored_layer = job.mode == RenderMode.INSTRUMENT_LAYER and job.end_s is not None and float(job.end_s) != -1.0
                        arrangement_start_ticks = (job.arrangement_start_ticks or 0) if selection_anchored_layer else job_completion_arrangement_start(completion_project, job)
                        duration_ticks = _safe_audio_duration_ticks(completion_project, arrangement_start_ticks, wav, audio, sr)
                        generated_clip = pre_analyzed_clip.model_copy(deep=True)
                        generated_clip.start_ticks = arrangement_start_ticks
                        generated_clip.duration_ticks = duration_ticks
                        if job.mode == RenderMode.EXTRACT_STEM and job.clip_id:
                            _, source_clip = find_clip(completion_project, job.clip_id)
                            inherit_extracted_stem_timing(completion_project, source_clip, generated_clip, job.source_start_s, job.source_end_s)
                        accompaniment.clips.append(generated_clip)
                    accompaniment.render_path = str(wav)
                    accompaniment.render_revision += 1
                self.raise_if_cancelled(job_id)
                return completion_project

            pool_entry: dict[str, Any] | None = None
            if job.mode == RenderMode.SOUND_GENERATE:
                try:
                    pool_entry = await asyncio.to_thread(
                        record_pool_entry,
                        self.render_root.parent,
                        project.id,
                        wav,
                        {
                            "prompt": caption,
                            "loop_ready": bool(job.sound_loop_ready),
                            "loop_crossfade_ms": float(job.sound_loop_crossfade_ms),
                            "loop_beats": int(job.sound_loop_beats),
                            "pitch": float(job.sound_pitch_shift),
                            "loudness": float(job.sound_loudness),
                            "reference_used": bool(job.source_audio),
                            "source_job_id": job.id,
                        },
                    )
                except ValueError as exc:
                    raise ValueError(f"generated sound completed but could not be recorded in the history pool: {exc}") from exc
            try:
                completion_project, _ = await asyncio.to_thread(self._commit_project_mutation, project.id, _merge_music)
            except BaseException:
                if pool_entry is not None:
                    try:
                        delete_pool_entry(pool_root(self.render_root.parent, project.id), pool_entry["id"])
                    except Exception:
                        logger.warning("Failed rolling back sound pool entry %s", pool_entry.get("id"), exc_info=True)
                raise
            self._record_stage_timing(job, "store_save_ms", (time.perf_counter() - save_t0) * 1000.0)
            self._publish_project(completion_project)
            if pool_entry is not None:
                event_bus.publish("sound_pool", {
                    "project_id": project.id,
                    "action": "created",
                    "entry": pool_entry,
                    "entry_id": pool_entry["id"],
                })
            diagnostic = outdir / "diagnostic.png"
            notes = first_vocal_notes(project)
            diag_fn = partial(write_diagnostic, diagnostic, project.model_copy(deep=True), list(notes), audio, sr)
            if self._use_async_diagnostics():
                with self._state_lock:
                    job.output_path = str(wav)
                    job.diagnostic_path = None
                    job.status = RenderJobStatus.COMPLETED
                    job.progress = 1.0
                    job.message = "completed"
                    job.finished_at = time.time()
                    self._dirty_job_ids.add(job.id)
                self._record_stage_timing(job, "total_audio_ready_ms", (time.perf_counter() - job_t0) * 1000.0)
                self._publish_job(job)
                self._spawn_background_diagnostic(self._run_simple_diagnostic_bg(job, diagnostic, diag_fn))
                return job
            diag_t0 = time.perf_counter()
            self._report_job_progress(job_id, 0.92, "writing acoustic diagnostic")
            await asyncio.to_thread(diag_fn)
            self._record_stage_timing(job, "diagnostics_ms", (time.perf_counter() - diag_t0) * 1000.0)
            with self._state_lock:
                job.output_path = str(wav)
                job.diagnostic_path = str(diagnostic)
                job.status = RenderJobStatus.COMPLETED
                job.progress = 1.0
                job.message = "completed"
                job.finished_at = time.time()
                self._dirty_job_ids.add(job.id)
            self._record_stage_timing(job, "total_audio_ready_ms", (time.perf_counter() - job_t0) * 1000.0)
            self._publish_job(job)
            return job
        except asyncio.CancelledError:
            self._cancel_job_on_task_cancel(job)
            raise
        except Exception as exc:
            self._record_job_exception(job, exc)
        self._publish_job(job)
        event_bus.publish("project_updated", {"project_id": job.project_id})
        return job

    async def run_separation(self, job_id: str, source_audio: str) -> RenderJob:
        job = self.jobs[job_id]
        job.status = RenderJobStatus.RUNNING
        job.message = "running local stem separation"
        job.progress = 0.05
        self._publish_job(job)
        job_t0 = time.perf_counter()
        try:
            source_audio = job.source_audio or source_audio
            project = await asyncio.to_thread(self.store.get, job.project_id)
            outdir = self.output_dir(project.id, job.id)
            vocals = outdir / "separated_vocal.wav"
            accompaniment = outdir / "separated_accompaniment.wav"
            if vocals.exists() and accompaniment.exists():
                latest_project = await asyncio.to_thread(self.store.get, project.id)
                integrated = job_created_clips(latest_project, job.id)
                integrated_labels = {clip.label for _track, clip in integrated}
                if "Separated vocal" in integrated_labels and "Separated instrumental" in integrated_labels:
                    self.raise_if_cancelled(job_id)
                    vocal_audio, vocal_sr = await asyncio.to_thread(read_audio, vocals)
                    diagnostic = outdir / "diagnostic.png"
                    provenance = "BDF_STUDIO_CI_SYNTH_FIXTURE=1 — ORCHESTRATION TEST AUDIO, NOT DEMUCS OUTPUT" if self.fixture_mode else "Demucs htdemucs local stem separation"
                    self._report_job_progress(job_id, 0.92, "adopting existing recovered stems")
                    await asyncio.to_thread(write_diagnostic, diagnostic, project, first_vocal_notes(project), vocal_audio, vocal_sr, None, provenance)
                    job.output_path = str(vocals)
                    job.diagnostic_path = str(diagnostic)
                    job.status = RenderJobStatus.COMPLETED
                    job.progress = 1.0
                    job.message = "completed; adopted existing recovered separated tracks"
                    job.finished_at = time.time()
                    self._publish_job(job)
                    event_bus.publish("project_updated", {"project_id": job.project_id})
                    return job
            engine_source, _ = await asyncio.to_thread(
                prepare_source_segment_input,
                Path(source_audio),
                outdir,
                job.source_start_s,
                job.source_end_s,
            )
            sep_t0 = time.perf_counter()
            if self.fixture_mode:
                await asyncio.to_thread(fixture_separate_stems, engine_source, vocals, accompaniment, progress=self._progress_callback(job_id))
            else:
                vocals, accompaniment = await asyncio.to_thread(self.stem_separator.separate, engine_source, outdir, cancellation=self.cancellation_token(job_id), progress=self._progress_callback(job_id))
            self._record_stage_timing(job, "separation_ms", (time.perf_counter() - sep_t0) * 1000.0)
            self.raise_if_cancelled(job_id)
            vocal_audio, vocal_sr = await asyncio.to_thread(read_audio, vocals)
            accompaniment_audio, accompaniment_sr = await asyncio.to_thread(read_audio, accompaniment)
            self._report_job_progress(job_id, 0.84, "integrating separated stems into arrangement")
            self.raise_if_cancelled(job_id)
            source_name = Path(source_audio).stem or "source"
            analysis_project = await asyncio.to_thread(self.store.get, project.id)
            pre_start = job_completion_arrangement_start(analysis_project, job)
            pre_integrated = job_created_clips(analysis_project, job.id)
            pre_vocal = next(((track, clip) for track, clip in pre_integrated if clip.label == "Separated vocal"), None)
            pre_acc = next(((track, clip) for track, clip in pre_integrated if clip.label == "Separated instrumental"), None)

            pre_vocal_clip = AudioClip(
                path=str(vocals),
                start_ticks=pre_start,
                duration_ticks=_safe_audio_duration_ticks(analysis_project, pre_start, vocals, vocal_audio, vocal_sr),
                label="Separated vocal",
                created_by_job_id=job.id,
            )
            if pre_vocal is None:
                await asyncio.to_thread(auto_analyze_clip_on_placement, analysis_project, pre_vocal_clip)
            else:
                pre_vocal_clip = pre_vocal[1].model_copy(deep=True)

            pre_acc_clip = AudioClip(
                path=str(accompaniment),
                start_ticks=pre_start,
                duration_ticks=_safe_audio_duration_ticks(analysis_project, pre_start, accompaniment, accompaniment_audio, accompaniment_sr),
                label="Separated instrumental",
                created_by_job_id=job.id,
            )
            if pre_acc is None:
                await asyncio.to_thread(auto_analyze_clip_on_placement, analysis_project, pre_acc_clip)

            extracted_track_candidate: Track | None = None
            extracted_midi_provenance: dict | None = None
            if job.auto_extract_vocal_midi and pre_vocal_clip is not None:
                already_extracted = any(
                    t.type == TrackType.VOCAL and t.created_by_job_id == job.id
                    for t in analysis_project.tracks
                )
                if not already_extracted:
                    self._report_job_progress(job_id, 0.89, "extracting separated vocal to editable MIDI/lyrics")
                    self.raise_if_cancelled(job_id)
                    midi_t0 = time.perf_counter()
                    try:
                        extracted_track, provenance_meta = await asyncio.to_thread(
                            vocal_midi_track_from_clip,
                            analysis_project.model_copy(deep=True),
                            pre_vocal_clip.model_copy(deep=True),
                        )
                        extracted_track.created_by_job_id = job.id
                        candidate_project = analysis_project.model_copy(deep=True)
                        if extracted_track.id not in {item.id for item in candidate_project.tracks}:
                            candidate_project.add_track(extracted_track.model_copy(deep=True))
                        validate_project(candidate_project)
                        extracted_track_candidate = extracted_track
                        extracted_midi_provenance = dict(provenance_meta)
                    except (JobCancelled, asyncio.CancelledError):
                        raise
                    except Exception as exc:
                        logger.warning("Skipping auto_extract_vocal_midi for job %s: %s", job.id, exc)
                    self._record_stage_timing(job, "midi_extract_ms", (time.perf_counter() - midi_t0) * 1000.0)

            self.raise_if_cancelled(job_id)
            save_t0 = time.perf_counter()

            def _merge_separation(completion_project: Project) -> str | None:
                arrangement_start_ticks = job_completion_arrangement_start(completion_project, job)
                integrated = job_created_clips(completion_project, job.id)
                existing_meta = next(
                    (item for item in completion_project.metadata.get("stem_separations", []) if item.get("job_id") == job.id),
                    None,
                )
                existing_vocal_id = existing_meta.get("vocal_track_id") if isinstance(existing_meta, dict) else None
                existing_acc_id = existing_meta.get("accompaniment_track_id") if isinstance(existing_meta, dict) else None
                existing_vocal = next(
                    (
                        (track, clip)
                        for track, clip in integrated
                        if (existing_vocal_id and track.id == existing_vocal_id)
                        or Path(str(clip.path)).name == vocals.name
                    ),
                    None,
                )
                existing_accompaniment = next(
                    (
                        (track, clip)
                        for track, clip in integrated
                        if (existing_acc_id and track.id == existing_acc_id)
                        or Path(str(clip.path)).name == accompaniment.name
                    ),
                    None,
                )
                if existing_vocal is not None:
                    vocal_track = existing_vocal[0]
                else:
                    vocal_track = completion_project.add_track(Track(name=f"Separated vocal — {source_name}", type=TrackType.AUDIO, color="#ff7b9c", created_by_job_id=job.id))
                    sep_vocal_clip = pre_vocal_clip.model_copy(deep=True)
                    sep_vocal_clip.start_ticks = arrangement_start_ticks
                    sep_vocal_clip.duration_ticks = _safe_audio_duration_ticks(completion_project, arrangement_start_ticks, vocals, vocal_audio, vocal_sr)
                    vocal_track.clips.append(sep_vocal_clip)
                vocal_track.render_path = str(vocals)
                vocal_track.render_revision += 1
                if existing_accompaniment is not None:
                    accompaniment_track = existing_accompaniment[0]
                else:
                    accompaniment_track = completion_project.add_track(Track(name=f"Separated instrumental — {source_name}", type=TrackType.AUDIO, color="#42c6a8", created_by_job_id=job.id))
                    sep_acc_clip = pre_acc_clip.model_copy(deep=True)
                    sep_acc_clip.start_ticks = arrangement_start_ticks
                    sep_acc_clip.duration_ticks = _safe_audio_duration_ticks(completion_project, arrangement_start_ticks, accompaniment, accompaniment_audio, accompaniment_sr)
                    accompaniment_track.clips.append(sep_acc_clip)
                accompaniment_track.render_path = str(accompaniment)
                accompaniment_track.render_revision += 1
                separations = [item for item in completion_project.metadata.get("stem_separations", []) if item.get("job_id") != job.id]
                separations.append({
                    "job_id": job.id,
                    "source_audio": str(source_audio),
                    "clip_id": job.clip_id,
                    "source_start_s": job.source_start_s,
                    "source_end_s": job.source_end_s,
                    "vocal_track_id": vocal_track.id,
                    "accompaniment_track_id": accompaniment_track.id,
                    "vocal_path": str(vocals),
                    "accompaniment_path": str(accompaniment),
                    "engine": "explicit CI separation fixture" if self.fixture_mode else "Demucs htdemucs",
                })
                completion_project.metadata["stem_separations"] = separations
                committed_midi_track_id = None
                existing_extracted = next(
                    (t for t in completion_project.tracks if t.type == TrackType.VOCAL and t.created_by_job_id == job.id),
                    None,
                )
                if existing_extracted is not None:
                    committed_midi_track_id = existing_extracted.id
                elif extracted_track_candidate is not None:
                    added_midi = completion_project.add_track(extracted_track_candidate.model_copy(deep=True))
                    committed_midi_track_id = added_midi.id
                    if extracted_midi_provenance is not None:
                        vm_convs = list(completion_project.metadata.get("vocal_midi_conversions", []))
                        prov = dict(extracted_midi_provenance)
                        prov["track_id"] = added_midi.id
                        vm_convs.append(prov)
                        completion_project.metadata["vocal_midi_conversions"] = vm_convs
                if committed_midi_track_id:
                    separations[-1]["extracted_vocal_track_id"] = committed_midi_track_id
                self.raise_if_cancelled(job_id)
                return committed_midi_track_id

            completion_project, extracted_midi_track_id = await asyncio.to_thread(
                self._commit_project_mutation,
                project.id,
                _merge_separation,
            )
            self._record_stage_timing(job, "store_save_ms", (time.perf_counter() - save_t0) * 1000.0)
            self._publish_project(completion_project)
            diagnostic = outdir / "diagnostic.png"
            provenance = "BDF_STUDIO_CI_SYNTH_FIXTURE=1 — ORCHESTRATION TEST AUDIO, NOT DEMUCS OUTPUT" if self.fixture_mode else "Demucs htdemucs local stem separation"
            completed_msg = (
                f"completed; added separated vocal/instrumental tracks and extracted vocal MIDI track for {source_name}"
                if extracted_midi_track_id
                else f"completed; added separated vocal/instrumental tracks for {source_name}"
            )
            diag_fn = partial(write_diagnostic, diagnostic, project.model_copy(deep=True), list(first_vocal_notes(project)), vocal_audio, vocal_sr, None, provenance)
            if self._use_async_diagnostics():
                with self._state_lock:
                    job.output_path = str(vocals)
                    job.diagnostic_path = None
                    job.status = RenderJobStatus.COMPLETED
                    job.progress = 1.0
                    job.message = completed_msg
                    job.finished_at = time.time()
                    self._dirty_job_ids.add(job.id)
                self._record_stage_timing(job, "total_audio_ready_ms", (time.perf_counter() - job_t0) * 1000.0)
                self._publish_job(job)
                self._spawn_background_diagnostic(self._run_simple_diagnostic_bg(job, diagnostic, diag_fn))
                return job
            diag_t0 = time.perf_counter()
            self._report_job_progress(job_id, 0.92, "writing acoustic diagnostic")
            await asyncio.to_thread(diag_fn)
            self._record_stage_timing(job, "diagnostics_ms", (time.perf_counter() - diag_t0) * 1000.0)
            with self._state_lock:
                job.output_path = str(vocals)
                job.diagnostic_path = str(diagnostic)
                job.status = RenderJobStatus.COMPLETED
                job.progress = 1.0
                job.message = completed_msg
                job.finished_at = time.time()
                self._dirty_job_ids.add(job.id)
            self._record_stage_timing(job, "total_audio_ready_ms", (time.perf_counter() - job_t0) * 1000.0)
            self._publish_job(job)
            return job
        except asyncio.CancelledError:
            self._cancel_job_on_task_cancel(job)
            raise
        except Exception as exc:
            self._record_job_exception(job, exc)
        self._publish_job(job)
        event_bus.publish("project_updated", {"project_id": job.project_id})
        return job

    async def run_svc(self, job_id: str, source_audio: str, reference_voice: str) -> RenderJob:
        job = self.jobs[job_id]
        job.status = RenderJobStatus.RUNNING
        job.message = f"running {self.vocal_engine_name} SVC"
        job.progress = 0.05
        self._publish_job(job)
        job_t0 = time.perf_counter()
        try:
            source_audio = job.source_audio or source_audio
            reference_voice = job.reference_voice or reference_voice
            project = await asyncio.to_thread(self.store.get, job.project_id)
            outdir = self.output_dir(project.id, job.id)
            wav = outdir / "svc.wav"
            if wav.exists():
                latest_project = await asyncio.to_thread(self.store.get, project.id)
                integrated = job_created_clips(latest_project, job.id)
                if integrated:
                    conversion_track = integrated[0][0]
                    self.raise_if_cancelled(job_id)
                    audio, sr = await asyncio.to_thread(read_audio, wav)
                    diagnostic = outdir / "diagnostic.png"
                    provenance = "BDF_STUDIO_CI_SYNTH_FIXTURE=1 — ORCHESTRATION TEST AUDIO, NOT MODEL OUTPUT" if self.fixture_mode else f"{self.vocal_engine_name} SVC"
                    self._report_job_progress(job_id, 0.92, "adopting existing recovered output")
                    await asyncio.to_thread(write_diagnostic, diagnostic, project, first_vocal_notes(project), audio, sr, None, provenance)
                    job.output_path = str(wav)
                    job.diagnostic_path = str(diagnostic)
                    job.status = RenderJobStatus.COMPLETED
                    job.progress = 1.0
                    job.message = f"completed; adopted existing recovered arrangement as {conversion_track.name}"
                    job.finished_at = time.time()
                    self._publish_job(job)
                    event_bus.publish("project_updated", {"project_id": job.project_id})
                    return job
            engine_source, _ = await asyncio.to_thread(
                prepare_source_segment_input,
                Path(source_audio),
                outdir,
                job.source_start_s,
                job.source_end_s,
            )
            svc_t0 = time.perf_counter()
            await asyncio.to_thread(self.vocal_engine.convert_voice, engine_source, Path(reference_voice), wav, cancellation=self.cancellation_token(job_id), progress=self._progress_callback(job_id), pitch_shift=job.pitch_shift, auto_shift=job.auto_shift)
            self._record_stage_timing(job, "svc_ms", (time.perf_counter() - svc_t0) * 1000.0)
            self.raise_if_cancelled(job_id)
            audio, sr = await asyncio.to_thread(read_audio, wav)
            self._report_job_progress(job_id, 0.84, "transcribing and integrating converted vocal")

            # SVC output is arrangement media, not just a side-file in the job card.
            # Keep each conversion on its own audio track so users can mute/compare/move
            # alternatives without accidentally doubling the score-rendered vocal track.
            source_name = Path(source_audio).stem or "source"
            self.raise_if_cancelled(job_id)
            transcribed_lyrics: list[TimedLyric] = []
            lyric_language = None
            lyric_error = None
            try:
                from bdf_studio.importers.audio import transcribe_lyric_words

                words, lyric_language = await asyncio.to_thread(transcribe_lyric_words, wav)
                transcribed_lyrics = [
                    TimedLyric(text=str(word["text"]), start=float(word["start"]), end=float(word["end"]))
                    for word in words
                ]
            except Exception as exc:
                # Missing optional ASR must never invent lyrics or invalidate an otherwise real conversion.
                lyric_error = _redact_string_paths(str(exc))

            analysis_project = await asyncio.to_thread(self.store.get, project.id)
            pre_start_ticks = job_completion_arrangement_start(analysis_project, job)
            editable_notes_rel: list[tuple[Note, float, float]] = []
            editable_language = lyric_language or "en"
            editable_error = None
            try:
                from bdf_studio.importers.audio import assign_lyrics_to_notes, audio_to_midi_notes

                raw_notes = await asyncio.to_thread(audio_to_midi_notes, wav, analysis_project)
                if not raw_notes:
                    raise RuntimeError("no stable monophonic pitch contour found in converted audio")
                placement_start_s = analysis_project.ticks_to_seconds(pre_start_ticks)
                reanchored_notes: list[Note] = []
                for note in raw_notes:
                    rel_start_s = analysis_project.ticks_to_seconds(note.start_ticks)
                    rel_end_s = analysis_project.ticks_to_seconds(note.start_ticks + note.duration_ticks)
                    new_start = pre_start_ticks + analysis_project.seconds_to_ticks_from(pre_start_ticks, rel_start_s)
                    new_end = pre_start_ticks + analysis_project.seconds_to_ticks_from(pre_start_ticks, rel_end_s)
                    note.start_ticks = new_start
                    note.duration_ticks = max(1, new_end - new_start)
                    reanchored_notes.append(note)
                    editable_notes_rel.append((note, rel_start_s, rel_end_s))
                assigned = assign_lyrics_to_notes(
                    reanchored_notes,
                    [
                        {
                            "text": word.text,
                            "start": word.start + placement_start_s,
                            "end": word.end + placement_start_s,
                        }
                        for word in transcribed_lyrics
                    ],
                    analysis_project,
                    lyric_language or "en",
                )
                if transcribed_lyrics and not assigned:
                    raise RuntimeError("transcribed lyrics could not be aligned to the converted melody")
                lyric_text = "".join(word.text for word in transcribed_lyrics)
                has_han = any("\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff" for char in lyric_text)
                has_latin = any(("a" <= char.lower() <= "z") for char in lyric_text)
                editable_language = "mixed" if has_han and has_latin else (lyric_language or "en")
            except Exception as exc:
                # The converted audio remains truthful and usable; editable-score extraction
                # is reported explicitly rather than replaced with fabricated notes/lyrics.
                editable_notes_rel = []
                editable_error = _redact_string_paths(str(exc))

            pre_duration_ticks = _safe_audio_duration_ticks(analysis_project, pre_start_ticks, wav, audio, sr)
            pre_conversion_clip = AudioClip(
                path=str(wav),
                start_ticks=pre_start_ticks,
                duration_ticks=pre_duration_ticks,
                label=f"SVC: {source_name}",
                transcribed_lyrics=transcribed_lyrics,
                created_by_job_id=job.id,
            )
            if not any(pair[1].created_by_job_id == job.id for pair in job_created_clips(analysis_project, job.id)):
                await asyncio.to_thread(auto_analyze_clip_on_placement, analysis_project, pre_conversion_clip)

            self.raise_if_cancelled(job_id)
            save_t0 = time.perf_counter()

            def _merge_svc(completion_project: Project) -> Track:
                arrangement_start_ticks = job_completion_arrangement_start(completion_project, job)
                editable_track = next(
                    (track for track in completion_project.tracks if track.created_by_job_id == job.id and track.type == TrackType.VOCAL),
                    None,
                )
                if editable_track is None and editable_notes_rel:
                    merged_notes: list[Note] = []
                    for note_item, rel_start_s, rel_end_s in editable_notes_rel:
                        placed_note = note_item.model_copy(deep=True)
                        new_start = arrangement_start_ticks + completion_project.seconds_to_ticks_from(arrangement_start_ticks, rel_start_s)
                        new_end = arrangement_start_ticks + completion_project.seconds_to_ticks_from(arrangement_start_ticks, rel_end_s)
                        placed_note.start_ticks = new_start
                        placed_note.duration_ticks = max(1, new_end - new_start)
                        merged_notes.append(placed_note)
                    editable_track = completion_project.add_track(
                        Track(
                            name=f"SVC score — {source_name}",
                            type=TrackType.VOCAL,
                            color="#c78bff",
                            language=editable_language,
                            reference_voice_path=str(reference_voice),
                            created_by_job_id=job.id,
                        )
                    )
                    editable_track.notes = merged_notes
                duration_ticks = _safe_audio_duration_ticks(completion_project, arrangement_start_ticks, wav, audio, sr)
                existing_svc_meta = next(
                    (item for item in completion_project.metadata.get("svc_conversions", []) if item.get("job_id") == job.id),
                    None,
                )
                existing_svc_track_id = existing_svc_meta.get("track_id") if isinstance(existing_svc_meta, dict) else None
                existing_conversion = next(
                    (
                        pair
                        for pair in job_created_clips(completion_project, job.id)
                        if (existing_svc_track_id and pair[0].id == existing_svc_track_id)
                        or Path(str(pair[1].path)).name == wav.name
                    ),
                    None,
                )
                if existing_conversion is not None:
                    conversion_track = existing_conversion[0]
                else:
                    conversion_track = completion_project.add_track(
                        Track(name=f"SVC — {source_name}", type=TrackType.AUDIO, color="#ff8f5a", created_by_job_id=job.id)
                    )
                    conversion_clip = pre_conversion_clip.model_copy(deep=True)
                    conversion_clip.start_ticks = arrangement_start_ticks
                    conversion_clip.duration_ticks = duration_ticks
                    conversion_track.clips.append(conversion_clip)
                conversion_track.render_path = str(wav)
                conversion_track.render_revision += 1
                conversions = [item for item in completion_project.metadata.get("svc_conversions", []) if item.get("job_id") != job.id]
                conversions.append(
                    {
                        "job_id": job.id,
                        "track_id": conversion_track.id,
                        "source_audio": str(source_audio),
                        "reference_voice": str(reference_voice),
                        "pitch_shift": job.pitch_shift,
                        "auto_shift": job.auto_shift,
                        "clip_id": job.clip_id,
                        "source_start_s": job.source_start_s,
                        "source_end_s": job.source_end_s,
                        "output_path": str(wav),
                        "lyric_language": lyric_language,
                        "lyric_word_count": len(transcribed_lyrics),
                        "lyric_transcription_error": lyric_error,
                        "editable_track_id": editable_track.id if editable_track is not None else None,
                        "editable_note_count": len(editable_track.notes) if editable_track is not None else 0,
                        "editable_score_error": editable_error,
                    }
                )
                completion_project.metadata["svc_conversions"] = conversions
                self.raise_if_cancelled(job_id)
                return conversion_track

            completion_project, conversion_track = await asyncio.to_thread(
                self._commit_project_mutation,
                project.id,
                _merge_svc,
            )
            self._record_stage_timing(job, "store_save_ms", (time.perf_counter() - save_t0) * 1000.0)
            self._publish_project(completion_project)

            diagnostic = outdir / "diagnostic.png"
            notes = first_vocal_notes(project)
            provenance = "BDF_STUDIO_CI_SYNTH_FIXTURE=1 — ORCHESTRATION TEST AUDIO, NOT MODEL OUTPUT" if self.fixture_mode else f"{self.vocal_engine_name} SVC"
            completed_msg = f"completed; added to arrangement as {conversion_track.name}"
            diag_fn = partial(write_diagnostic, diagnostic, project.model_copy(deep=True), list(notes), audio, sr, None, provenance)
            if self._use_async_diagnostics():
                with self._state_lock:
                    job.output_path = str(wav)
                    job.diagnostic_path = None
                    job.status = RenderJobStatus.COMPLETED
                    job.progress = 1.0
                    job.message = completed_msg
                    job.finished_at = time.time()
                    self._dirty_job_ids.add(job.id)
                self._record_stage_timing(job, "total_audio_ready_ms", (time.perf_counter() - job_t0) * 1000.0)
                self._publish_job(job)
                self._spawn_background_diagnostic(self._run_simple_diagnostic_bg(job, diagnostic, diag_fn))
                return job
            diag_t0 = time.perf_counter()
            self._report_job_progress(job_id, 0.92, "writing acoustic diagnostic")
            await asyncio.to_thread(diag_fn)
            self._record_stage_timing(job, "diagnostics_ms", (time.perf_counter() - diag_t0) * 1000.0)
            with self._state_lock:
                job.output_path = str(wav)
                job.diagnostic_path = str(diagnostic)
                job.status = RenderJobStatus.COMPLETED
                job.progress = 1.0
                job.message = completed_msg
                job.finished_at = time.time()
                self._dirty_job_ids.add(job.id)
            self._record_stage_timing(job, "total_audio_ready_ms", (time.perf_counter() - job_t0) * 1000.0)
            self._publish_job(job)
            return job
        except asyncio.CancelledError:
            self._cancel_job_on_task_cancel(job)
            raise
        except Exception as exc:
            self._record_job_exception(job, exc)
        self._publish_job(job)
        event_bus.publish("project_updated", {"project_id": job.project_id})
        return job

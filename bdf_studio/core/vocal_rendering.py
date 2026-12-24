"""Clip-local vocal render input construction.

The clip-local renderer intentionally supports a bounded exact subset: step,
plain-linear, and shaped tempo maps (using scaled local tick units when the public
64-piece curved boundaries would otherwise fall on fractional ticks); combined
legacy/clip Vocal Control envelopes localized with exact boundary anchors; and
explicit symbolic continuation carry-in for clips beginning with melisma. Breath
markers outside rendered clip shells are post-render donor-noise overlays rather
than neural inputs, so they do not force whole-track fallback; the render service
applies them once after arrangement-timeline assembly. Inputs outside that bounded
subset fall back to the legacy whole-track render rather than silently changing
acoustic meaning.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import numpy as np
import soundfile as sf

from bdf_studio.core.audio import read_audio
from bdf_studio.core.breath import apply_breath_events, load_reference_audio
from bdf_studio.core.diagnostics import extract_f0, write_f0_json
from bdf_studio.core.expression import envelope_value
from bdf_studio.core.models import (
    CLIP_VOCAL_CONTROL_LANES,
    EnvelopePoint,
    Project,
    TempoPoint,
    Track,
    TrackType,
    VocalAutomation,
    VocalClip,
    effective_note_language,
)
from bdf_studio.core.platform_utils import atomic_replace, read_text_shared
from bdf_studio.core.render_fingerprint import canonical_json, fnv1a64, vocal_render_input_hash


class ClipLocalRenderUnsupported(ValueError):
    """Raised when a vocal clip cannot be rendered independently without changing meaning."""


CLIP_RENDER_PREROLL_SECONDS = 0.1


class RenderedF0NotFound(RuntimeError):
    """Raised when no usable fresh vocal render/independent mix exists."""


class RenderedF0Stale(RuntimeError):
    """Raised when only stale assembled render output exists."""


class RenderedF0CacheError(RuntimeError):
    """Raised when a derived rendered-F0 cache is unreadable."""


def rendered_f0_payload(project: Project, track: Track, independent_cache_dir: Path) -> dict:
    """Read extracted F0 for a fresh assembled vocal render or independent clip mix."""
    if track.type != TrackType.VOCAL:
        raise RenderedF0NotFound("fresh vocal render is not available")
    assembled_fresh = bool(
        track.render_path
        and Path(track.render_path).exists()
        and track.render_fingerprint
        and track.render_fingerprint == vocal_render_input_hash(project, track)
    )
    if assembled_fresh:
        wav = Path(track.render_path)
        f0_path = wav.parent / "f0.json"
        source = "fresh-rendered-f0"
    else:
        independent_mix = build_independent_vocal_mix(project, track, independent_cache_dir)
        if independent_mix is not None:
            wav = independent_mix
            f0_path = wav.parent / f"{wav.stem}.f0.json"
            source = "fresh-independent-clip-f0"
        else:
            if not track.render_path:
                raise RenderedF0NotFound("fresh vocal render is not available")
            raise RenderedF0Stale("vocal render is stale; render the current score before inspecting rendered pitch")
    if not wav.exists():
        raise RenderedF0NotFound("vocal render file is missing")
    if not f0_path.exists():
        times, values = extract_f0(wav)
        write_f0_json(f0_path, times, values)
    try:
        payload = json.loads(read_text_shared(f0_path, encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RenderedF0CacheError("rendered F0 cache is unreadable") from exc
    payload["source"] = source
    return payload


def vocal_clip_render_preroll_seconds(project: Project, spec: VocalClipRenderSpec) -> float:
    """Return lead-in pre-roll retained before clip start_ticks so initial consonants survive."""
    start_s = float(project.ticks_to_seconds(int(spec.clip.start_ticks)))
    if start_s <= 1e-6:
        return 0.0
    return min(CLIP_RENDER_PREROLL_SECONDS, start_s)


def position_vocal_clip_audio(
    project: Project,
    start_ticks: int,
    preroll_seconds: float,
    data: np.ndarray,
    sample_rate: int,
) -> tuple[int, np.ndarray]:
    """Shift clip start earlier by pre-roll, clipping negative timeline lead-in if needed."""
    shifted_s = float(project.ticks_to_seconds(int(start_ticks))) - max(0.0, float(preroll_seconds or 0.0))
    if shifted_s < 0.0:
        skip_samples = int(round((-shifted_s) * sample_rate))
        return 0, data[skip_samples:] if skip_samples < len(data) else data[:0]
    return int(round(shifted_s * sample_rate)), data


@dataclass
class VocalClipRenderSpec:
    """Self-contained local render input for one durable vocal clip."""

    clip: VocalClip
    project: Project
    track: Track
    fingerprint: str
    continuation_seed: dict | None = None


def _clip_members(track: Track, clip: VocalClip):
    return sorted(
        (note for note in track.notes if note.clip_id == clip.id),
        key=lambda note: (note.start_ticks, note.pitch, note.id),
    )


def _curved_tempo_tick_scale(project: Project, offset_ticks: int) -> int:
    """Return the local tick-unit scale needed for exact curved-piece boundaries.

    The public shaped curve is a 64-piece linear approximation. Multiplying both
    tick positions and PPQ by 64 leaves all times unchanged while making every
    fractional piece boundary an integer in the self-contained local project.
    Curves ending at or before the clip start do not need rescaling because the
    local initial BPM already carries their boundary value.
    """
    points = project.normalized_tempo_map()
    for previous, point in zip(points, points[1:], strict=False):
        if point.curve == "linear" and point.curve_mid_bpm is not None and int(point.ticks) > int(offset_ticks):
            span = int(point.ticks) - int(previous.ticks)
            if span > 0 and span % 64:
                return 64
    return 1


def _expanded_exact_tempo_map(project: Project, tick_scale: int = 1, offset_ticks: int = 0) -> list[TempoPoint]:
    """Expand shaped curves into the exact public 64-piece linear approximation."""
    points = project.normalized_tempo_map()
    expanded: list[TempoPoint] = [points[0].model_copy(deep=True)]
    for original_previous, point in zip(points, points[1:], strict=False):
        if point.curve == "linear" and point.curve_mid_bpm is not None and int(point.ticks) <= int(offset_ticks):
            copy = point.model_copy(deep=True)
            copy.ticks = int(copy.ticks) * tick_scale
            expanded.append(copy)
        elif point.curve == "linear" and point.curve_mid_bpm is not None:
            scaled_start = int(original_previous.ticks) * tick_scale
            scaled_end = int(point.ticks) * tick_scale
            span = scaled_end - scaled_start
            pieces = 64
            if span <= 0 or span % pieces:
                raise ClipLocalRenderUnsupported(
                    "shaped curved tempo transition boundaries cannot be represented exactly in local tick units; whole-track rendering is required"
                )
            for index in range(1, pieces):
                ratio = index / pieces
                expanded.append(
                    TempoPoint(
                        ticks=int(scaled_start + span * index // pieces),
                        bpm=float(Decimal.from_float(Project._raw_curve_bpm_at(original_previous.bpm, point.bpm, ratio, point.curve_mid_bpm)).quantize(Decimal("0.000000001"), rounding=ROUND_HALF_UP)),
                        curve="linear",
                        curve_mid_bpm=None,
                    )
                )
            expanded.append(
                TempoPoint(ticks=scaled_end, bpm=point.bpm, curve="linear", curve_mid_bpm=None)
            )
        else:
            copy = point.model_copy(deep=True)
            copy.ticks = int(copy.ticks) * tick_scale
            expanded.append(copy)
    return expanded


def _translated_tempo_map(project: Project, offset_ticks: int) -> tuple[float, list[TempoPoint], int]:
    """Translate global tempo automation so a clip start becomes local tick zero.

    Step/plain-linear segments translate directly. Shaped curves are expanded into
    their exact public piecewise-linear representation; when necessary the local
    project uses 64× tick units (with 64× PPQ) so fractional public piece
    boundaries remain exact integer positions rather than forcing whole-track
    rendering.
    """
    tick_scale = _curved_tempo_tick_scale(project, offset_ticks)
    points = _expanded_exact_tempo_map(project, tick_scale, offset_ticks)
    scaled_offset = int(offset_ticks) * tick_scale
    translated: list[TempoPoint] = []
    for point in points[1:]:
        local_tick = int(point.ticks) - scaled_offset
        if local_tick <= 0:
            continue
        translated.append(
            TempoPoint(
                ticks=local_tick,
                bpm=point.bpm,
                curve=point.curve,
                curve_mid_bpm=point.curve_mid_bpm,
            )
        )
    return project.bpm_at(offset_ticks), translated, tick_scale


def _localized_envelope_segment(points: list[EnvelopePoint], start: int, end: int) -> list[EnvelopePoint]:
    """Extract the exact effective envelope segment sounding inside one clip shell."""
    if not points:
        return []
    ordered = sorted(points, key=lambda point: point.ticks)

    def _boundary_attrs(target_tick: int) -> tuple[float | None, bool | None, str]:
        voiced_state: bool | None = None
        for pt in ordered:
            if int(pt.ticks) <= target_tick:
                if getattr(pt, "voiced", None) is not None:
                    voiced_state = bool(pt.voiced)
            else:
                break

        if target_tick < int(ordered[0].ticks):
            return None, voiced_state, "step"
        if target_tick > int(ordered[-1].ticks):
            return None, voiced_state, "linear"
        if target_tick == int(ordered[0].ticks):
            return getattr(ordered[0], "absolute_pitch", None), voiced_state, ordered[0].curve
        if target_tick == int(ordered[-1].ticks):
            return getattr(ordered[-1], "absolute_pitch", None), voiced_state, ordered[-1].curve

        for left, right in zip(ordered, ordered[1:], strict=False):
            lt = int(left.ticks)
            rt = int(right.ticks)
            if lt <= target_tick <= rt:
                l_abs = getattr(left, "absolute_pitch", None)
                r_abs = getattr(right, "absolute_pitch", None)
                if left.curve == "step":
                    abs_val = r_abs if target_tick >= rt else l_abs
                elif l_abs is not None and r_abs is not None:
                    span = max(1e-9, float(rt - lt))
                    ratio = float(target_tick - lt) / span
                    abs_val = float(l_abs) + (float(r_abs) - float(l_abs)) * ratio
                elif target_tick == lt:
                    abs_val = l_abs
                elif target_tick == rt:
                    abs_val = r_abs
                else:
                    abs_val = None
                return abs_val, voiced_state, left.curve
        return None, voiced_state, "linear"

    localized: list[EnvelopePoint] = []
    if not any(int(point.ticks) == start for point in ordered):
        skip_start = (
            (start < int(ordered[0].ticks) and getattr(ordered[0], "absolute_pitch", None) is not None)
            or (start > int(ordered[-1].ticks) and getattr(ordered[-1], "absolute_pitch", None) is not None)
        )
        if not skip_start:
            value = envelope_value(ordered, start)
            abs_val, voiced_val, curve = _boundary_attrs(start)
            localized.append(
                EnvelopePoint(
                    ticks=0,
                    value=value,
                    curve=curve,
                    voiced=voiced_val,
                    absolute_pitch=abs_val,
                )
            )
    for point in ordered:
        if start <= int(point.ticks) < end:
            copy = point.model_copy(deep=True)
            copy.ticks = int(copy.ticks) - start
            localized.append(copy)
    # The end point itself is outside the owned shell, but it is still the right
    # interpolation vertex for every time inside the shell. Omit the synthetic end
    # vertex when the envelope already ended before or starts after the clip on an
    # absolute-pitch point so we do not linearly drag the pitch toward relative 0 cents.
    skip_end = (
        (end > int(ordered[-1].ticks) and getattr(ordered[-1], "absolute_pitch", None) is not None)
        or (end < int(ordered[0].ticks) and getattr(ordered[0], "absolute_pitch", None) is not None)
    )
    if not skip_end:
        end_abs, end_voiced, _ = _boundary_attrs(end)
        localized.append(
            EnvelopePoint(
                ticks=max(1, end - start),
                value=envelope_value(ordered, end),
                curve="linear",
                voiced=end_voiced,
                absolute_pitch=end_abs,
            )
        )
    return localized


def _continuation_seed_for_clip(track: Track, members) -> dict | None:
    """Capture the nearest preceding sung lyric needed by a leading '-' continuation.

    The seed is symbolic score input, not a claim about undocumented neural cross-clip
    context. It must participate in the render fingerprint because editing the source
    lyric changes how this clip's first continuation should be sung.
    """
    first = members[0]
    if first.lyric.strip() not in {"-", "+"}:
        return None
    rest_lyrics = {"", "_", "sp", "ap", "sil", "pau", "br", "r"}
    max_continuation_gap_ticks = 480 * 4
    source = None
    prev_end_ticks: int | None = None
    for note in track.active_vocal_notes():
        if prev_end_ticks is not None and int(note.start_ticks) - prev_end_ticks > max_continuation_gap_ticks:
            source = None
        if note.id == first.id:
            break
        lyric = note.lyric.strip()
        if lyric.lower() in rest_lyrics:
            source = None
        elif lyric not in {"-", "+"}:
            source = note
        prev_end_ticks = int(note.start_ticks) + int(note.duration_ticks)
    if source is None:
        raise ClipLocalRenderUnsupported(
            "vocal clip starts with a melisma continuation but no preceding sung lyric exists; whole-track rendering is required"
        )
    return {
        "lyric": source.lyric,
        "language": effective_note_language(source, track),
        "phoneme_symbols": [phoneme.symbol for phoneme in source.phonemes],
    }


def _seeded_clip_fingerprint(base_fingerprint: str, continuation_seed: dict | None) -> str:
    if continuation_seed is None:
        return base_fingerprint
    return fnv1a64(canonical_json({"base_hash": base_fingerprint, "continuation_seed": continuation_seed}))


def build_vocal_clip_render_input(project: Project, track: Track, clip: VocalClip) -> VocalClipRenderSpec:
    """Build an exact clip-local project/track render input or fail loudly.

    Notes, breaths, and Vocal Control points remain absolute in project storage;
    this helper shifts only the deep-copied render input. Legacy and clip-owned
    automation are localized as one stable effective envelope. Clip-owned automation
    from other clips is deliberately not part of this clip's input.
    """
    if clip.disabled:
        raise ClipLocalRenderUnsupported("disabled vocal clips have no sounding render input")
    members = _clip_members(track, clip)
    if not members:
        raise ClipLocalRenderUnsupported("active vocal clip has no member notes")
    start = int(clip.start_ticks)
    end = int(clip.end_ticks)
    if any(note.start_ticks < start or note.end_ticks > end for note in members):
        raise ClipLocalRenderUnsupported("vocal clip member notes escape the clip shell")

    bpm, tempo_points, tempo_tick_scale = _translated_tempo_map(project, start)

    automation = VocalAutomation()
    for lane in CLIP_VOCAL_CONTROL_LANES:
        clip_points = [
            point
            for point in getattr(clip.automation, lane)
            if start <= int(point.ticks) <= end
        ]
        legacy_points = list(getattr(track.automation, lane))
        legacy_ticks = [int(point.ticks) for point in sorted(legacy_points, key=lambda point: point.ticks)]
        if len(set(legacy_ticks)) != len(legacy_ticks):
            raise ClipLocalRenderUnsupported(
                "legacy track-level Vocal Control has duplicate same-tick points; whole-track rendering is required"
            )
        clip_ticks = {int(point.ticks) for point in clip_points}
        filtered_legacy = [point for point in legacy_points if int(point.ticks) not in clip_ticks]
        combined_points = [
            point.model_copy(deep=True)
            for point in [*filtered_legacy, *clip_points]
        ]
        localized = _localized_envelope_segment(combined_points, start, end)
        if tempo_tick_scale != 1:
            for point in localized:
                point.ticks = int(point.ticks) * tempo_tick_scale
        setattr(automation, lane, localized)

    local_track = track.model_copy(deep=True)
    local_track.notes = []
    for note in members:
        copy = note.model_copy(deep=True)
        copy.start_ticks = (int(copy.start_ticks) - start) * tempo_tick_scale
        copy.duration_ticks = int(copy.duration_ticks) * tempo_tick_scale
        local_track.notes.append(copy)
    local_track.breaths = []
    for breath in track.breaths:
        if start <= int(breath.start_ticks) < end:
            copy = breath.model_copy(deep=True)
            copy.start_ticks = (int(copy.start_ticks) - start) * tempo_tick_scale
            copy.duration_ticks = int(copy.duration_ticks) * tempo_tick_scale
            local_track.breaths.append(copy)
    local_track.automation = automation
    local_track.vocal_clips = []
    local_track.clips = []
    local_track.midi_clips = []

    local_project = project.model_copy(deep=True)
    local_project.tracks = [local_track]
    local_project.chord_track.clips = []
    local_project.video_track.clip = None
    local_project.bpm = bpm
    local_project.ppq = int(local_project.ppq) * tempo_tick_scale
    local_project.tempo_map = tempo_points

    continuation_seed = _continuation_seed_for_clip(track, members)
    fingerprint = _seeded_clip_fingerprint(vocal_render_input_hash(local_project, local_track), continuation_seed)
    return VocalClipRenderSpec(
        clip=clip,
        project=local_project,
        track=local_track,
        fingerprint=fingerprint,
        continuation_seed=continuation_seed,
    )


def build_vocal_clip_render_plan(project: Project, track: Track) -> list[VocalClipRenderSpec]:
    """Build specs for every sounding clip, or raise one truthful unsupported reason."""
    active_notes = track.active_vocal_notes()
    if not active_notes:
        raise ClipLocalRenderUnsupported("vocal render requires at least one note in an active vocal clip")
    clips = {clip.id: clip for clip in track.vocal_clips or []}
    orphans = [note for note in active_notes if not note.clip_id or note.clip_id not in clips]
    if orphans:
        raise ClipLocalRenderUnsupported("vocal track has legacy orphan notes outside durable clips; whole-track rendering is required")
    specs: list[VocalClipRenderSpec] = []
    for clip in sorted(track.vocal_clips or [], key=lambda item: (item.start_ticks, item.id)):
        if clip.disabled or not _clip_members(track, clip):
            continue
        specs.append(build_vocal_clip_render_input(project, track, clip))
    covered = {note.id for spec in specs for note in spec.track.notes}
    if covered != {note.id for note in active_notes}:
        raise ClipLocalRenderUnsupported("active vocal notes are not fully covered by active durable clips")
    if not specs:
        raise ClipLocalRenderUnsupported("no active vocal clips contain notes")
    return specs


def breaths_outside_clip_render_spans(track: Track, specs: list[VocalClipRenderSpec]):
    """Active breath events not owned by any rendered clip shell.

    These are still truthful post-render donor-noise overlays, but they cannot be
    baked into any one independent clip cache. The render service applies them once
    to the assembled arrangement-timeline vocal instead.
    """
    spans = [(int(spec.clip.start_ticks), int(spec.clip.end_ticks)) for spec in specs]
    return [
        breath.model_copy(deep=True)
        for breath in track.active_breaths()
        if not any(start <= int(breath.start_ticks) < end for start, end in spans)
    ]


def independent_vocal_clip_render_sources(project: Project, track: Track, allow_unowned_breaths: bool = False) -> list[tuple[VocalClip, Path]] | None:
    """Return fresh clip-local rendered sources when they exactly represent current input.

    Browser playback/export use the default strict mode because they schedule raw clip
    files without a post-render overlay stage. Offline generation-input mixes may opt
    into unowned breaths and apply those overlays once after arrangement assembly.
    """
    if getattr(track, "vocal_render_mode", None) != "clip_local":
        return None
    active_notes = track.active_vocal_notes()
    if not active_notes:
        return None
    clips = {clip.id: clip for clip in track.vocal_clips or []}
    used: dict[str, VocalClip] = {}
    for note in active_notes:
        clip = clips.get(note.clip_id)
        if clip is None or clip.disabled:
            return None
        used[clip.id] = clip
    spans = [(int(clip.start_ticks), int(clip.end_ticks)) for clip in used.values()]
    for breath in track.active_breaths():
        if not allow_unowned_breaths and not any(start <= int(breath.start_ticks) < end for start, end in spans):
            return None
    sources: list[tuple[VocalClip, Path]] = []
    for clip in sorted(used.values(), key=lambda item: (int(item.start_ticks), item.id)):
        if not clip.render_path or not clip.render_fingerprint:
            return None
        try:
            spec = build_vocal_clip_render_input(project, track, clip)
        except ClipLocalRenderUnsupported:
            return None
        if spec.fingerprint != clip.render_fingerprint:
            return None
        path = Path(clip.render_path)
        if not path.is_absolute():
            path = Path.cwd() / path
        if not path.exists():
            return None
        try:
            info = sf.info(str(path))
            if info.frames <= 0 or info.samplerate <= 0:
                return None
        except Exception:
            return None
        sources.append((clip, path))
    return sources or None


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def audio_cache_file_valid(path: Path) -> bool:
    """Validate a soundfile cache against its atomic SHA-256 sidecar."""
    checksum_path = Path(str(path) + ".sha256")
    if not path.exists() or not checksum_path.exists():
        return False
    try:
        info = sf.info(str(path))
        if info.frames <= 0 or info.samplerate <= 0:
            return False
        return _file_sha256(path) == read_text_shared(checksum_path, encoding="utf-8").strip()
    except Exception:
        return False


def _reference_donor_cache_token(track: Track) -> dict:
    """Identify reference-audio content visible to post-render breath extraction."""
    raw = track.reference_voice_path
    if not raw:
        return {"path": None, "missing": True}
    path = Path(raw)
    if not path.exists():
        return {"path": raw, "missing": True}
    try:
        return {"path": raw, "sha256": _file_sha256(path)}
    except OSError:
        return {"path": raw, "unreadable": True}


def _decoded_independent_vocal_render_sources(project: Project, track: Track):
    """Decode fresh independent vocal sources and identify once-only outside breaths."""
    sources = independent_vocal_clip_render_sources(project, track, allow_unowned_breaths=True)
    if sources is None:
        return None
    decoded = []
    sample_rates = set()
    for clip, path in sources:
        audio, sample_rate = read_audio(path)
        if not len(audio):
            raise RuntimeError(f"independent vocal clip render is empty: {path}")
        decoded.append((clip, path, audio, sample_rate))
        sample_rates.add(sample_rate)
    if len(sample_rates) != 1:
        raise RuntimeError("independent vocal clip renders use mixed sample rates; render the vocal track again")
    sample_rate = sample_rates.pop()
    spans = [(int(clip.start_ticks), int(clip.end_ticks)) for clip, _path in sources]
    outside_breaths = [
        breath.model_copy(deep=True)
        for breath in track.active_breaths()
        if not any(start <= int(breath.start_ticks) < end for start, end in spans)
    ]
    return decoded, sample_rate, outside_breaths


def _assemble_independent_vocal_mix_audio(project: Project, track: Track, decoded, sample_rate: int, outside_breaths) -> np.ndarray:
    """Assemble fresh clips on the arrangement timeline and apply outside breaths once."""
    prepared = []
    channels = 1
    length = 1
    for clip, _path, audio, _sample_rate in decoded:
        if audio.ndim == 1:
            audio = audio[:, None]
        offset, audio = position_vocal_clip_audio(
            project,
            int(clip.start_ticks),
            float(getattr(clip, "render_preroll_seconds", 0.0) or 0.0),
            audio,
            sample_rate,
        )
        channels = max(channels, audio.shape[1])
        length = max(length, offset + len(audio))
        prepared.append((offset, audio))
    mixed = np.zeros((length, channels), dtype=np.float32)
    for offset, audio in prepared:
        if audio.shape[1] < channels:
            if audio.shape[1] == 1:
                audio = audio.repeat(channels, axis=1)
            else:
                widened = np.zeros((len(audio), channels), dtype=audio.dtype)
                widened[:, :audio.shape[1]] = audio
                audio = widened
        end = min(length, offset + len(audio))
        if end > offset:
            mixed[offset:end] += audio[:end - offset, :channels].astype(np.float32, copy=False)
    if not len(mixed):
        raise RuntimeError("independent vocal clip mix is empty")
    peak = float(np.max(np.abs(mixed))) if mixed.size else 0.0
    if peak > 0.98:
        mixed *= 0.98 / peak
    if outside_breaths:
        required_end = max(
            project.ticks_to_seconds(breath.start_ticks)
            + project.tick_duration_seconds(breath.start_ticks, max(1, breath.duration_ticks))
            for breath in outside_breaths
        )
        required_samples = int(np.ceil(required_end * sample_rate))
        if required_samples > len(mixed):
            padding = required_samples - len(mixed)
            mixed = np.concatenate([mixed, np.zeros((padding, mixed.shape[1]), dtype=mixed.dtype)], axis=0)
        overlay_track = track.model_copy(deep=True)
        overlay_track.breaths = outside_breaths
        reference_audio, reference_sample_rate = load_reference_audio(track.reference_voice_path)
        mixed, _breath_result = apply_breath_events(
            mixed,
            sample_rate,
            project,
            overlay_track,
            reference_audio,
            reference_sample_rate,
        )
    return mixed


def independent_vocal_mix_audio(project: Project, track: Track) -> tuple[np.ndarray, int] | None:
    """Render the exact independent arrangement-timeline vocal mix without cache persistence."""
    prepared_input = _decoded_independent_vocal_render_sources(project, track)
    if prepared_input is None:
        return None
    decoded, sample_rate, outside_breaths = prepared_input
    return _assemble_independent_vocal_mix_audio(project, track, decoded, sample_rate, outside_breaths), sample_rate


def build_independent_vocal_mix(project: Project, track: Track, cache_dir: Path) -> Path | None:
    """Materialize a content-addressed arrangement-timeline mix of fresh vocal clips.

    Unlike interactive raw-clip playback, this offline buffer can exactly include
    unowned gap/trailing breath overlays: they are post-render donor-noise additions
    applied once after clip assembly rather than neural inputs to any clip.
    """
    prepared_input = _decoded_independent_vocal_render_sources(project, track)
    if prepared_input is None:
        return None
    decoded, sample_rate, outside_breaths = prepared_input
    breath_payloads = []
    for breath in sorted(outside_breaths, key=lambda item: (item.start_ticks, item.duration_ticks, item.id)):
        payload = breath.model_dump(mode="json")
        payload.pop("id", None)
        breath_payloads.append(payload)
    key_payload = {
        "schema": "independent-vocal-mix-v4",
        "ppq": project.ppq,
        "tempo_map": [point.model_dump(mode="json") for point in project.normalized_tempo_map()],
        "outside_breaths": breath_payloads,
        "reference_donor": _reference_donor_cache_token(track),
        "sources": [
            {
                "clip_id": clip.id,
                "fingerprint": clip.render_fingerprint,
                "preroll_seconds": round(float(getattr(clip, "render_preroll_seconds", 0.0) or 0.0), 6),
                "sha256": _file_sha256(path),
                "start_ticks": int(clip.start_ticks),
            }
            for clip, path, _audio, _sample_rate in decoded
        ],
    }
    digest = hashlib.sha256(canonical_json(key_payload).encode("utf-8")).hexdigest()[:24]
    cache_dir.mkdir(parents=True, exist_ok=True)
    output = cache_dir / f"independent-vocal-mix-{digest}.wav"
    checksum_output = Path(str(output) + ".sha256")
    if output.exists():
        if audio_cache_file_valid(output):
            return output
        output.unlink(missing_ok=True)
        checksum_output.unlink(missing_ok=True)
    mixed = _assemble_independent_vocal_mix_audio(project, track, decoded, sample_rate, outside_breaths)
    temporary = cache_dir / f".{output.stem}.{uuid.uuid4().hex}.tmp.wav"
    temporary_checksum = None
    try:
        sf.write(str(temporary), mixed, sample_rate, subtype="PCM_24")
        atomic_replace(temporary, output)
        checksum = _file_sha256(output)
        temporary_checksum = Path(str(checksum_output) + f".{uuid.uuid4().hex}.tmp")
        temporary_checksum.write_text(checksum, encoding="utf-8")
        atomic_replace(temporary_checksum, checksum_output)
    finally:
        temporary.unlink(missing_ok=True)
        if temporary_checksum is not None:
            temporary_checksum.unlink(missing_ok=True)
    return output

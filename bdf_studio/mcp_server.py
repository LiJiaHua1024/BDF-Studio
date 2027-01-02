from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from bdf_studio.core import editing
from bdf_studio.core.audio_editing import (
    coerce_warp_marker_payloads,
    process_audio_clip,
    reset_clip_warp_markers,
    retarget_warp_markers_for_tempo_change,
    set_clip_analyzed_bpm,
    set_clip_start_at_warp_position,
    set_clip_warp_enabled,
    set_clip_warp_mode,
    slide_clip_warp,
    sync_clip_warp_to_project,
    update_clip_warp_markers,
    vocal_midi_track_from_clip,
)
from bdf_studio.core.audio_file_imports import (
    copy_audio_imports_to_uploads,
    place_imported_audio_file_batch,
)
from bdf_studio.core.bounce import bounce_track_in_place
from bdf_studio.core.builtin_templates import (
    build_builtin_project_template,
    builtin_project_template_catalog,
)
from bdf_studio.core.chords import (
    configure_chord_track,
    create_default_chord_clip,
    delete_chord_clip,
    duplicate_chord_clip,
    insert_chord_after,
    move_chord_clip,
    resize_chord_clip,
    resize_chord_event,
    set_chord_clip_loops,
    update_chord_event,
)
from bdf_studio.core.consolidation import consolidate_project_clips
from bdf_studio.core.freeze import FrozenTrackLockError
from bdf_studio.core.freeze_ops import freeze_track, unfreeze_track
from bdf_studio.core.fx_library import (
    apply_chain_to_project,
    chain_for_target,
    delete_user_chain,
    library_payload,
    library_root,
    rename_user_chain,
    save_user_chain,
    set_effect_like,
)
from bdf_studio.core.handoff import (
    HandoffService,
    export_handoff_package,
    prepare_clip_handoff,
    prepare_rendered_vocal_track,
    prepare_stems_handoff,
)
from bdf_studio.core.harmony import create_harmony_track, harmony_catalog
from bdf_studio.core.instrument_library import InstrumentLibrary
from bdf_studio.core.instrument_unison import (
    add_instrument_unison_layer,
    apply_instrument_unison_preset,
    configure_instrument_unison,
    delete_instrument_unison_layer,
    duplicate_instrument_unison_layer,
    instrument_unison_preset_snapshot,
    reorder_instrument_unison_layer,
    update_instrument_unison_layer,
)
from bdf_studio.core.instruments import AI_INSTRUMENTS, create_ai_instrument_track
from bdf_studio.core.media_library import (
    delete_media_file,
    delete_smart_collection,
    filter_media_smart_collection,
    list_media,
    load_smart_collections,
    place_media_clip,
    upsert_smart_collection,
)
from bdf_studio.core.media_library import media_entry as core_media_entry
from bdf_studio.core.media_library import rename_media as rename_media_entry
from bdf_studio.core.media_library import (
    update_media_organization as update_media_organization_entry,
)
from bdf_studio.core.midi_clips import (
    create_midi_clip,
    create_midi_track,
    delete_midi_clip,
    duplicate_midi_clip,
    move_midi_clip,
    paste_midi_clip,
    place_imported_midi_project,
    replace_midi_clip_controller_curve,
    replace_midi_clip_notes,
    split_midi_clip,
    update_midi_clip,
)
from bdf_studio.core.mixed_file_imports import place_imported_mixed_file_batch
from bdf_studio.core.models import (
    RenderMode,
    Track,
    TrackType,
    new_id,
    set_project_master_volume,
    set_project_room_size,
)
from bdf_studio.core.musicxml_imports import place_imported_musicxml_project
from bdf_studio.core.mv_scene import (
    patch_project_mv_scene,
    project_mv_scene,
    validate_mv_scene_patch,
)
from bdf_studio.core.partial_clips import (
    copy_vocal_clip,
    copy_vocal_note_range,
    delete_vocal_clip,
    delete_vocal_note_range,
    duplicate_arrangement_time_range,
    duplicate_vocal_clip,
    move_arrangement_time_range,
    move_vocal_note_range,
    move_vocal_note_ranges,
    paste_arrangement_time_range,
    paste_vocal_clip,
    paste_vocal_note_ranges,
    paste_vocal_notes,
    resize_vocal_clip,
    set_vocal_clip_disabled,
    split_vocal_clip_at,
    split_vocal_note_range,
)
from bdf_studio.core.partial_clips import delete_clip_time_range as delete_clip_time_range_operation
from bdf_studio.core.partial_clips import move_clip_time_range as move_clip_time_range_operation
from bdf_studio.core.partial_clips import (
    set_clip_time_range_disabled as set_clip_time_range_disabled_operation,
)
from bdf_studio.core.partial_clips import split_clip_time_range as split_clip_time_range_operation
from bdf_studio.core.payload_validation import coerce_vocal_paste_notes
from bdf_studio.core.pitch import transpose_notes_preserve_intervals
from bdf_studio.core.platform_utils import configure_utf8_stdio, env_get, uvicorn_loop_options
from bdf_studio.core.playback_loop import patch_playback_loop
from bdf_studio.core.project_store import (
    ProjectStore,
    normalize_project_folders,
    normalize_project_tags,
)
from bdf_studio.core.pronunciation import (
    apply_manual_phoneme_override,
    apply_pronunciation_override,
    pronunciation_candidates,
    pronunciation_payload,
    reset_pronunciation_override,
)
from bdf_studio.core.runtime_diagnostics import collect_runtime_diagnostics
from bdf_studio.core.sample_library import LocalSampleLibrary
from bdf_studio.core.score_batch_imports import place_imported_score_file_batch
from bdf_studio.core.score_range import slice_project_score_range
from bdf_studio.core.service_discovery import loopback_request_headers, loopback_server_base_url
from bdf_studio.core.sound_pool import (
    delete_pool_entry,
    load_pool_index,
    place_pool_entry_in_project,
    pool_root,
    rename_pool_entry,
)
from bdf_studio.core.speech import storyboard_rows_from_script, synthesize_speech_line_preview
from bdf_studio.core.speech_storyboard import (
    load_speech_storyboard_rows,
    save_speech_storyboard_rows,
)
from bdf_studio.core.templates import LocalTemplateLibrary
from bdf_studio.core.unison import (
    add_unison_voice,
    apply_unison_preset,
    configure_unison,
    delete_unison_voice,
    duplicate_unison_voice,
    reorder_unison_voice,
    unison_preset_snapshot,
    update_unison_voice,
)
from bdf_studio.core.video import (
    configure_video_track,
    detach_video_audio,
    import_video_clip,
    reattach_video_audio,
    replace_video_clip,
    update_video_clip,
)
from bdf_studio.core.video_composer import (
    create_video_composer_session as create_video_composer_session_record,
)
from bdf_studio.core.video_composer import (
    prepare_video_music_scoring,
    record_video_composer_generation,
    video_composer_sessions,
)
from bdf_studio.core.vocal_imports import place_imported_vocal_midi_project
from bdf_studio.core.vocal_rendering import rendered_f0_payload
from bdf_studio.core.voice_library import VoiceLibrary
from bdf_studio.core.voice_operations import delete_voice_with_project_cleanup
from bdf_studio.engines.acemusic_flash import (
    AceMusicFlashClient,
    import_flash_session_to_project,
    start_flash_project_session,
)
from bdf_studio.engines.vram import vram_manager
from bdf_studio.exporters.abc_score import export_abc_file, project_to_abc
from bdf_studio.exporters.master import (
    export_compressed_master,
    export_master_wav,
    export_stems_zip,
)
from bdf_studio.exporters.midi_lrc import export_lrc, export_midi
from bdf_studio.exporters.svp import export_svp
from bdf_studio.exporters.ufdata import export_ufdata
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.exporters.video import VideoExportSettings, export_project_video
from bdf_studio.exporters.vpr import export_vpr
from bdf_studio.importers.audio import project_from_audio
from bdf_studio.importers.midi import import_midi
from bdf_studio.importers.musicxml import import_musicxml
from bdf_studio.importers.svp import import_svp
from bdf_studio.importers.ufdata import import_ufdata
from bdf_studio.server.render_service import RenderService
from bdf_studio.server.render_service import project_mutation_lock as shared_project_mutation_lock

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(env_get("BDF_STUDIO_DATA_DIR", ROOT / "data"))
_LAZY_RUNTIME_ATTRS = frozenset({
    "UPLOADS",
    "store",
    "render_service",
    "flash_client",
    "handoff_service",
    "template_library",
    "sample_library",
})
_RUNTIME_LOCK = threading.RLock()
_RUNTIME: dict[str, Any] = {}
_RUNTIME_DATA_DIR: Path | None = None
_RUNTIME_OWNED_OBJS: dict[int, Any] = {}
_UNSET = object()


def _data_dir() -> Path:
    return Path(DATA)


def _cleanup_stale_runtime_globals() -> None:
    ns = globals()
    for name in _LAZY_RUNTIME_ATTRS:
        existing = ns.get(name, _UNSET)
        if existing is not _UNSET and id(existing) in _RUNTIME_OWNED_OBJS:
            ns.pop(name, None)


def _check_mcp_runtime_dependencies() -> dict[str, Any]:
    """Perform a non-intrusive startup self-check (stderr-only warnings to keep stdio JSON-RPC pure)."""
    import importlib.util
    import os
    import sys

    issues: list[str] = []
    numba_ok = importlib.util.find_spec("numba") is not None
    if not numba_ok:
        issues.append("optional/required dependency 'numba' is not importable")
    cache_ok = True
    try:
        from bdf_studio.core.platform_utils import runtime_cache_dir

        probe_dir = runtime_cache_dir("mcp_probe")
        probe = probe_dir / f".probe_{os.getpid()}"
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        cache_ok = False
        issues.append(f"runtime cache directory is not writable: {exc}")
    if issues:
        sys.stderr.write("[bdf-mcp] startup self-check warning: " + "; ".join(issues) + "\n")
        sys.stderr.flush()
    return {"numba_available": numba_ok, "cache_writable": cache_ok, "issues": issues}


def _ensure_runtime() -> dict[str, Any]:
    global _RUNTIME_DATA_DIR
    data_dir = _data_dir()
    with _RUNTIME_LOCK:
        if _RUNTIME and _RUNTIME_DATA_DIR == data_dir:
            return _RUNTIME
        _cleanup_stale_runtime_globals()
        dep_status = _check_mcp_runtime_dependencies()
        uploads = data_dir / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        project_store = ProjectStore(data_dir / "projects")
        service = RenderService(project_store, data_dir / "renders")
        service.completed_render_output_callback = _mirror_completed_render_job
        flash = AceMusicFlashClient()
        handoff = HandoffService(data_dir, background_watcher=False)
        templates = LocalTemplateLibrary(data_dir / "templates", data_dir / "template_instances")
        samples = LocalSampleLibrary(data_dir / "samples")
        runtime = {
            "UPLOADS": uploads,
            "store": project_store,
            "render_service": service,
            "flash_client": flash,
            "handoff_service": handoff,
            "template_library": templates,
            "sample_library": samples,
            "startup_dependency_check": dep_status,
        }
        if len(_RUNTIME_OWNED_OBJS) > 256:
            _RUNTIME_OWNED_OBJS.clear()
        for value in runtime.values():
            _RUNTIME_OWNED_OBJS[id(value)] = value
        _RUNTIME.clear()
        _RUNTIME.update(runtime)
        _RUNTIME_DATA_DIR = data_dir
        return _RUNTIME


def _runtime_attr(name: str) -> Any:
    override = globals().get(name, _UNSET)
    if override is not _UNSET and id(override) not in _RUNTIME_OWNED_OBJS:
        return override
    return _ensure_runtime()[name]


def _uploads() -> Path:
    override = globals().get("UPLOADS", _UNSET)
    if override is not _UNSET and id(override) not in _RUNTIME_OWNED_OBJS:
        path = Path(override)
        path.mkdir(parents=True, exist_ok=True)
        return path
    return _ensure_runtime()["UPLOADS"]


def _store() -> ProjectStore:
    return _runtime_attr("store")


def _render_service() -> RenderService:
    return _runtime_attr("render_service")


def _flash_client() -> AceMusicFlashClient:
    return _runtime_attr("flash_client")


def _handoff_service() -> HandoffService:
    return _runtime_attr("handoff_service")


def _template_library() -> LocalTemplateLibrary:
    return _runtime_attr("template_library")


def _sample_library() -> LocalSampleLibrary:
    return _runtime_attr("sample_library")


def __getattr__(name: str) -> Any:
    if name in _LAZY_RUNTIME_ATTRS:
        return _runtime_attr(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | _LAZY_RUNTIME_ATTRS)


@contextmanager
def _project_mutation_lock(project_id: str):
    with shared_project_mutation_lock(_store(), project_id):
        yield


async def _await_mcp_render(coro, *jobs):
    service = _render_service()
    try:
        return await coro
    except asyncio.CancelledError:
        for job in jobs:
            if job is None:
                continue
            current = service.jobs.get(job.id) or service.get_job_snapshot(job.id)
            if current is None or current.status.value in {"queued", "running"}:
                with suppress(Exception):
                    service.cancel_job(job.id)
        raise


render_handoff_mirrors: dict[str, dict] = {}
render_handoff_mirror_futures = {}
render_handoff_state_lock = threading.Lock()
render_handoff_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bdf-studio-mcp-handoff-mirror")


def _perform_completed_render_mirror(job) -> None:
    handoff = _handoff_service()
    try:
        artifact = handoff.mirror_completed_render(job, _store().get(job.project_id))
        if artifact:
            with render_handoff_state_lock:
                if len(render_handoff_mirrors) >= 64:
                    render_handoff_mirrors.pop(next(iter(render_handoff_mirrors)))
                render_handoff_mirrors[job.id] = {"ok": True, "artifact": artifact}
    except Exception as exc:
        handoff.record_error("mirror_render", exc)
        with render_handoff_state_lock:
            if len(render_handoff_mirrors) >= 64:
                render_handoff_mirrors.pop(next(iter(render_handoff_mirrors)))
            render_handoff_mirrors[job.id] = {"ok": False, "operation": "mirror_render", "error": str(exc)}


def _mirror_completed_render_job(job) -> None:
    # The completion hook runs inside the MCP event loop. Perform file copying in
    # one bounded worker and let render-tool responses await that worker without
    # blocking other MCP traffic.
    snapshot = job.model_copy(deep=True)
    with render_handoff_state_lock:
        if len(render_handoff_mirror_futures) >= 64:
            render_handoff_mirror_futures.pop(next(iter(render_handoff_mirror_futures)))
        render_handoff_mirror_futures[job.id] = render_handoff_executor.submit(_perform_completed_render_mirror, snapshot)


async def render_job_payload(result) -> dict:
    payload = result.model_dump(mode="json")
    with render_handoff_state_lock:
        future = render_handoff_mirror_futures.pop(result.id, None)
    if future is not None:
        try:
            await asyncio.wrap_future(future)
        except Exception as exc:
            with render_handoff_state_lock:
                render_handoff_mirrors[result.id] = {"ok": False, "operation": "mirror_render", "error": str(exc)}
    with render_handoff_state_lock:
        mirror = render_handoff_mirrors.pop(result.id, None)
    if mirror:
        payload["handoff_mirror"] = mirror
    return payload


def mirror_export_to_handoff(project, output: Path, fmt: str) -> dict | None:
    if fmt not in {"wav", "stems"}:
        return None
    handoff = _handoff_service()
    try:
        artifact = handoff.mirror_export_file(project, output, fmt)
    except Exception as exc:
        handoff.record_error("mirror_export", exc)
        return {"ok": False, "operation": "mirror_export", "error": str(exc)}
    return {"ok": True, "artifact": artifact} if artifact else None


def notify_web(project) -> None:
    """Best-effort loopback SSE notification for an already-open workstation."""
    try:
        import urllib.request

        body = json.dumps(project.model_dump(mode="json")).encode("utf-8")
        req = urllib.request.Request(
            loopback_server_base_url() + "/api/internal/project-updated",
            data=body,
            headers=loopback_request_headers(),
            method="POST",
        )
        urllib.request.urlopen(req, timeout=0.25).read()
    except Exception:
        pass


def notify_project_deleted(project_id: str) -> None:
    try:
        import urllib.request

        body = json.dumps({"project_id": project_id}).encode("utf-8")
        req = urllib.request.Request(
            loopback_server_base_url() + "/api/internal/project-deleted",
            data=body,
            headers=loopback_request_headers(),
            method="POST",
        )
        urllib.request.urlopen(req, timeout=0.25).read()
    except Exception:
        pass


def notify_sound_pool(payload: dict) -> None:
    try:
        import urllib.request
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/sound-pool-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
    except Exception:
        pass


def notify_template_library(action: str, template: dict | None = None, template_id: str = "") -> None:
    try:
        import urllib.request
        payload = {"action": action, "template": template, "template_id": template_id or str((template or {}).get("id") or "")}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/template-library-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
    except Exception:
        pass


def notify_fx_library(action: str, effect_type: str = "", chain: dict | None = None, chain_id: str = "") -> None:
    try:
        import urllib.request
        payload = {"action": action, "effect_type": effect_type, "chain": chain, "chain_id": chain_id or str((chain or {}).get("id") or "")}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/fx-library-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
    except Exception:
        pass


def notify_sample_library(action: str, sample: dict | None = None, sample_id: str = "") -> None:
    try:
        import urllib.request
        payload = {"action": action, "sample": sample, "sample_id": sample_id or str((sample or {}).get("id") or "")}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/sample-library-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
    except Exception:
        pass


def notify_generated_sound_pool_entry(project_id: str, job_id: str) -> None:
    try:
        entry = next((item for item in load_pool_index(pool_root(_data_dir(), project_id)) if item.get("source_job_id") == job_id), None)
        if entry:
            notify_sound_pool({"project_id": project_id, "action": "created", "entry": entry, "entry_id": entry["id"]})
    except Exception:
        pass


def notify_speech_storyboard(project_id: str, rows: list[dict]) -> None:
    try:
        import urllib.request
        body = json.dumps({"project_id": project_id, "rows": rows}, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/speech-storyboard-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
    except Exception:
        pass


def notify_media(media: dict, action: str) -> None:
    try:
        import urllib.request
        body = json.dumps({"action": action, "media": media}).encode("utf-8")
        req = urllib.request.Request(loopback_server_base_url() + "/api/internal/media-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(req, timeout=0.25).read()
    except Exception:
        pass


def notify_voice_library(payload: dict) -> None:
    try:
        import urllib.request
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(loopback_server_base_url() + "/api/internal/voice-library-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(req, timeout=0.25).read()
    except Exception:
        pass


def notify_instrument_library(payload: dict) -> None:
    try:
        import urllib.request
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(loopback_server_base_url() + "/api/internal/instrument-library-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(req, timeout=0.25).read()
    except Exception:
        pass


def notify_soundfont_library(payload: dict) -> None:
    try:
        import urllib.request
        body = json.dumps(dict(payload, event="soundfont_library")).encode("utf-8")
        req = urllib.request.Request(loopback_server_base_url() + "/api/internal/instrument-library-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(req, timeout=0.25).read()
    except Exception:
        pass


_SUPPORTED_TRACK_LANGUAGES = frozenset({
    "zh", "zh-cn", "mandarin", "cmn",
    "en", "en-us", "en-gb", "english",
    "ja", "jp", "japanese",
    "yue", "cantonese", "zh-hk",
    "mixed", "multilingual", "zh-en", "en-zh",
    "mixed-yue", "yue-en", "en-yue", "cantonese-english",
})


def _validate_mcp_export_output_path(output_path: str, allowed_suffixes: set[str], label: str) -> Path:
    raw = str(output_path or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError(f"{label} output_path must be a non-empty local path")
    candidate = Path(raw).expanduser()
    if candidate.is_symlink():
        raise ValueError(f"{label} output_path must not be a symbolic link")
    resolved = candidate.resolve()
    if resolved.exists() and resolved.is_dir():
        raise ValueError(f"{label} output_path must be a file path, not a directory")
    if not any(resolved.name.lower().endswith(suffix) for suffix in allowed_suffixes):
        allowed_text = ", ".join(sorted(allowed_suffixes))
        raise ValueError(f"{label} output_path must end with one of: {allowed_text}")
    export_root = (env_get("BDF_STUDIO_MCP_EXPORT_ROOT", "") or "").strip()
    if export_root:
        allowed_root = Path(export_root).expanduser().resolve()
        if not resolved.is_relative_to(allowed_root):
            raise ValueError(f"{label} output_path must stay inside BDF_STUDIO_MCP_EXPORT_ROOT")
    return resolved


def dumps(value) -> str:
    compact = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(compact) > 65536:
        return compact
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def create_project(title: str = "Untitled BDF Studio Project") -> str:
    project = _store().create(title)
    notify_web(project)
    return dumps(project.model_dump(mode="json"))


def list_projects() -> str:
    return dumps(_store().list())


def get_project(project_id: str) -> str:
    return dumps(_store().get(project_id).model_dump(mode="json"))


def get_project_summary(project_id: str, max_notes_per_track: int = 16) -> str:
    """Return a compact human-readable overview of a project's tempo, meter, tracks, clips, and note previews."""
    from bdf_studio.core.musical_units import build_project_summary

    project = _store().get(project_id)
    return dumps(build_project_summary(project, max_notes_per_track=max_notes_per_track))


def musical_convert(
    project_id: str = "",
    positions: list[int | float | str] | None = None,
    durations: list[int | float | str] | None = None,
    pitches: list[int | str] | None = None,
    chords: list[str] | None = None,
    reference_position: int | float | str = "1:1",
    include_ruler: bool = False,
    start_bar: int = 1,
    bar_count: int = 16,
    bpm: float = 120.0,
    time_signature: str = "4/4",
    ppq: int = 480,
) -> str:
    """Convert musical units and inspect a project's exact tempo/meter bar ruler without side effects."""
    from bdf_studio.mcp_gateway import musical_convert_impl

    return musical_convert_impl(
        project_id=project_id,
        positions=positions,
        durations=durations,
        pitches=pitches,
        chords=chords,
        reference_position=reference_position,
        include_ruler=include_ruler,
        start_bar=start_bar,
        bar_count=bar_count,
        bpm=bpm,
        time_signature=time_signature,
        ppq=ppq,
    )


def save_midi_sample(project_id: str, clip_id: str, name: str, description: str = "", tags: str = "") -> str:
    """Save a General MIDI/AI-instrument clip as a local editable sample; not ACE community sample parity."""
    project = _store().get(project_id)
    sample = _sample_library().save_midi_sample(project, clip_id, name, description, [item.strip() for item in tags.split(",") if item.strip()])
    notify_sample_library("created", sample)
    return json.dumps(sample, ensure_ascii=False)


def save_vocal_sample(project_id: str, track_id: str, clip_id: str, name: str, description: str = "", tags: str = "") -> str:
    """Save a durable vocal clip as a local editable sample preserving notes, lyrics/phonemes, clip Vocal Control, and breaths."""
    project = _store().get(project_id)
    sample = _sample_library().save_vocal_sample(project, track_id, clip_id, name, description, [item.strip() for item in tags.split(",") if item.strip()])
    notify_sample_library("created", sample)
    return json.dumps(sample, ensure_ascii=False)


def save_arrangement_sample(project_id: str, track_id: str, start_ticks: int, end_ticks: int, name: str, description: str = "", tags: str = "") -> str:
    """Save one vocal/MIDI arrangement score range as a local editable sample; multi-lane/audio/community capture is not implied."""
    project = _store().get(project_id)
    sample = _sample_library().save_arrangement_sample(project, track_id, start_ticks, end_ticks, name, description, [item.strip() for item in tags.split(",") if item.strip()])
    notify_sample_library("created", sample)
    return json.dumps(sample, ensure_ascii=False)


def _sample_tags(tags: str) -> list[str]:
    return [item.strip() for item in tags.split(",") if item.strip()]


def save_audio_sample(project_id: str, clip_id: str, name: str = "", description: str = "", tags: str = "", start_ticks: int | None = None, end_ticks: int | None = None) -> str:
    """Save one audio clip or validated arrangement-selection intersection as a durable local media sample."""
    project = _store().get(project_id)
    sample = _sample_library().save_audio_sample(project, clip_id, name, description, _sample_tags(tags), start_ticks, end_ticks)
    notify_sample_library("created", sample)
    return json.dumps(sample, ensure_ascii=False)


def save_video_sample(project_id: str, name: str = "", description: str = "", tags: str = "") -> str:
    """Save the single video lane clip as a durable local media sample; partial video slicing is out of scope."""
    project = _store().get(project_id)
    sample = _sample_library().save_video_sample(project, name, description, _sample_tags(tags))
    notify_sample_library("created", sample)
    return json.dumps(sample, ensure_ascii=False)


def _media_sample_insert_payload(result: dict) -> dict:
    return {key: (value.model_dump(mode="json") if hasattr(value, "model_dump") else value) for key, value in result.items()}


def insert_audio_sample(project_id: str, sample_id: str, start_ticks: int, target_track_id: str = "") -> str:
    """Insert a local audio sample at exact arrangement ticks onto a compatible target or a fresh audio track."""
    samples = _sample_library()
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = samples.insert_audio_sample(project, sample_id, start_ticks, target_track_id or None)
        save_and_notify(project)
    return json.dumps(_media_sample_insert_payload(result), ensure_ascii=False)


def insert_video_sample(project_id: str, sample_id: str, start_ticks: int) -> str:
    """Insert a local video sample into an empty video lane at exact arrangement ticks."""
    samples = _sample_library()
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = samples.insert_video_sample(project, sample_id, start_ticks)
        save_and_notify(project)
    return json.dumps(_media_sample_insert_payload(result), ensure_ascii=False)


def list_sample_clips(query: str = "") -> str:
    """List/search local editable sample clips. No community catalog or cloud download behavior is implied."""
    return json.dumps(_sample_library().list_samples(query), ensure_ascii=False)


def insert_sample_clip(project_id: str, sample_id: str, target_track_id: str, start_ticks: int) -> str:
    """Insert a local editable MIDI/vocal sample clip into a compatible target track at an arrangement tick."""
    samples = _sample_library()
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = samples.insert_sample(project, sample_id, target_track_id, start_ticks)
        save_and_notify(project)
    return json.dumps({key: (value.model_dump(mode="json") if hasattr(value, "model_dump") else value) for key, value in result.items() if key != "project"}, ensure_ascii=False)


def delete_sample_clip(sample_id: str) -> str:
    """Delete a local sample clip without affecting clips already inserted into projects."""
    deleted = _sample_library().delete_sample(sample_id)
    if deleted:
        notify_sample_library("deleted", sample_id=sample_id)
    return json.dumps({"ok": deleted})


def save_project_template(project_id: str, name: str, description: str = "", tags: str = "") -> str:
    """Save a project as a local user-defined song template with independent packaged media assets; not ACE community/cloud template parity."""
    from bdf_studio.core.voice_library import PREMADE_VOICE_ROOT

    store_obj = _store()
    tlib = _template_library()
    project = store_obj.get(project_id)
    allowed_roots = [_data_dir(), PREMADE_VOICE_ROOT, store_obj.root.parent, tlib.root.parent]
    result = tlib.save_template(
        project,
        name,
        description,
        [item.strip() for item in tags.split(",") if item.strip()],
        voice_profiles=voice_library().list(),
        allowed_media_roots=allowed_roots,
    )
    notify_template_library("created", result)
    return json.dumps(result, ensure_ascii=False)


def list_project_templates(query: str = "") -> str:
    """List/search local user-defined song templates. No community catalog or cloud download behavior is implied."""
    return json.dumps(_template_library().list_templates(query), ensure_ascii=False)


def instantiate_project_template(template_id: str, title: str | None = None) -> str:
    """Instantiate a local template as a new independent project with copied/remapped assets."""
    project = _template_library().instantiate(template_id, _store(), title)
    notify_web(project)
    return json.dumps(project.model_dump(mode="json"), ensure_ascii=False)


def delete_project_template(template_id: str) -> str:
    """Delete a local template without deleting already instantiated project assets."""
    deleted = _template_library().delete_template(template_id)
    if deleted:
        notify_template_library("deleted", template_id=template_id)
    return json.dumps({"ok": deleted})


def export_project_template(template_id: str, target_path: str) -> str:
    """Export a local template as a portable .bdf-template.zip package with validated assets and voice-reference metadata."""
    safe_target = _validate_mcp_export_output_path(target_path, {".bdf-template.zip"}, "template export")
    return json.dumps(_template_library().export_template(template_id, safe_target), ensure_ascii=False)


def import_project_template(package_path: str) -> str:
    """Validate and import a portable .bdf-template.zip package into the local template library."""
    template = _template_library().import_template(Path(package_path))
    notify_template_library("imported", template)
    return json.dumps(template, ensure_ascii=False)


def list_builtin_project_templates() -> str:
    """List the original zero-copyright built-in starter project templates."""
    return json.dumps(builtin_project_template_catalog(), ensure_ascii=False)


def create_builtin_project_template(template_id: str, title: str | None = None, locale: str | None = None) -> str:
    """Create a normal editable project from an original built-in starter template; locale selects pure zh/en names."""
    project = build_builtin_project_template(template_id, title, locale)
    _store().save(project)
    notify_web(project)
    return json.dumps(project.model_dump(mode="json"), ensure_ascii=False)


def duplicate_project(project_id: str, title: str | None = None) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        source = store_obj.get(project_id)
        duplicate = type(source).model_validate(source.model_dump())
        duplicate.id = new_id("project")
        duplicate.title = title or f"{source.title} Copy"
        duplicate.metadata = dict(source.metadata or {})
        duplicate.metadata["pinned"] = False
        templates = _template_library()
        duplicate = templates.detach_instance_assets(duplicate)
        try:
            save_and_notify(duplicate)
        except Exception:
            templates.cleanup_instance_assets(duplicate.id, store=store_obj)
            raise
    return dumps(duplicate.model_dump(mode="json"))


def organize_project(project_id: str, pinned: bool | None = None, tags: list[str] | None = None, folders: list[str] | None = None) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        metadata = dict(project.metadata or {})
        if pinned is not None:
            metadata["pinned"] = bool(pinned)
        if tags is not None:
            metadata["tags"] = normalize_project_tags(tags)
        if folders is not None:
            metadata["folders"] = normalize_project_folders(folders)
        project.metadata = metadata
        project.save(store_obj.path_for(project.id))
        notify_web(project)
    return dumps(project.model_dump(mode="json"))


def set_mv_style(project_id: str, style: dict) -> str:
    """Patch the lyric-video (MV) scene. Keys: archetype (cover_lyrics film strip | portrait arched window, made for 9:16 | kinetic big-type poster | cinema framed artwork in a gallery | score melody capsules | vinyl record arc | visualizer rings | cassette tape), aspect (16:9|9:16|1:1), resolution, fps, seed, intensity (calm|groove|stage), visualizer (visualizer look only), palette, colors, font, font_family, finish, lyric_scale, show_title, title, artist, cover (image path), background_media (image/video that replaces the cover as the big picture). Values set to "auto" follow the archetype."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        scene = patch_project_mv_scene(project, style)
        save_and_notify(project)
    return dumps({"project": project.id, "mv": scene.model_dump()})


def render_mv_still(project_id: str, seconds: list[float], output_dir: str, style: dict | None = None) -> str:
    """Render lyric-video stills (PNG) at the given song times so the look can be checked before exporting the MP4. `style` is an optional unsaved MV scene patch."""
    from bdf_studio.exporters.mv_video import render_mv_stills

    project = _store().get(project_id)
    scene = project_mv_scene(project)
    if style:
        scene = validate_mv_scene_patch(style, scene)
    out_dir = Path(output_dir).expanduser()
    paths = render_mv_stills(project, [float(s) for s in seconds], out_dir, scene=scene)
    return dumps({"project": project.id, "stills": [str(p) for p in paths]})


def set_playback_loop(project_id: str, start_ticks: Any = None, end_ticks: Any = None, enabled: Any = None, clear: Any = False) -> str:
    """Set, toggle, or clear the durable playback loop used by transport and loop-range export."""
    if start_ticks is not None and (isinstance(start_ticks, bool) or not isinstance(start_ticks, int)):
        raise ValueError("playback loop start_ticks must be a non-negative integer, not boolean or string")
    if end_ticks is not None and (isinstance(end_ticks, bool) or not isinstance(end_ticks, int)):
        raise ValueError("playback loop end_ticks must be a non-negative integer, not boolean or string")
    if enabled is not None and not isinstance(enabled, bool):
        raise ValueError("playback loop enabled must be a boolean")
    if not isinstance(clear, bool):
        raise ValueError("playback loop clear must be a boolean")
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        loop = patch_playback_loop(project, start_ticks, end_ticks, enabled, clear)
        save_and_notify(project)
    return dumps({"project": project.id, "playback_loop": loop})


def delete_project(project_id: str) -> str:
    store_obj = _store()
    templates = _template_library()
    with _project_mutation_lock(project_id):
        if not store_obj.delete(project_id):
            raise KeyError(f"project not found: {project_id}")
        templates.cleanup_instance_assets(project_id)
    notify_project_deleted(project_id)
    return dumps({"deleted": True, "project_id": project_id})


def list_media_files() -> str:
    return dumps(list_media(_uploads()))


def list_smart_collections() -> str:
    """List persistent user-defined smart media collections and their validated rules."""
    return dumps(load_smart_collections(_uploads()))


def save_smart_collection(name: str, rules: list[dict], match: str = "all", collection_id: str | None = None) -> str:
    """Create or update a smart media collection over real media metadata rules."""
    collection = upsert_smart_collection(_uploads(), {"name": name, "match": match, "rules": rules}, collection_id)
    notify_media(collection, "smart_collection_updated")
    return dumps(collection)


def delete_smart_media_collection(collection_id: str) -> str:
    collection = delete_smart_collection(_uploads(), collection_id)
    notify_media(collection, "smart_collection_deleted")
    return dumps({"deleted": True, "collection": collection})


def filter_media_by_smart_collection(collection_id: str) -> str:
    uploads_dir = _uploads()
    collection = next((item for item in load_smart_collections(uploads_dir) if item.get("id") == collection_id), None)
    if collection is None:
        raise KeyError("smart collection not found")
    return dumps(filter_media_smart_collection(list_media(uploads_dir), collection))


def import_arrangement_files_into_project(project_id: str, paths: list[str], start_ticks: int = 0, split_polyphony: bool = False) -> str:
    """Atomically import a mixed score+audio batch onto empty arrangement canvas in order.

    Paths must include at least one supported score file (.mid/.midi/.musicxml/.xml/.mxl/.ufdata)
    and one supported audio file (.wav/.flac/.ogg/.mp3/.m4a/.aac/.aiff/.aif/.ape). This explicit
    BDF Studio interpretation places each file independently in original order with file tick zero
    at start_ticks. Exact occupied-lane multi-file reuse/insertion remains undocumented and is
    therefore not claimed.
    """
    store_obj = _store()
    uploads_dir = _uploads()
    score_suffixes = {".mid", ".midi", ".musicxml", ".xml", ".mxl", ".ufdata"}
    audio_suffixes = {".wav", ".flac", ".ogg", ".mp3", ".m4a", ".aac", ".aiff", ".aif", ".ape"}
    local_paths = [Path(raw) for raw in paths]
    suffixes = [path.suffix.lower() for path in local_paths]
    if len(local_paths) < 2 or any(not path.exists() for path in local_paths):
        raise ValueError("mixed arrangement import requires at least two existing files")
    if any(suffix not in score_suffixes | audio_suffixes for suffix in suffixes) or not any(suffix in score_suffixes for suffix in suffixes) or not any(suffix in audio_suffixes for suffix in suffixes):
        raise ValueError("mixed arrangement import requires at least one supported score file and one supported audio file")
    items = []
    audio_sources = []
    audio_positions = []
    for index, (path, suffix) in enumerate(zip(local_paths, suffixes, strict=False)):
        if suffix in score_suffixes:
            if suffix in {".mid", ".midi"}:
                parsed = ("midi", import_midi(path, title=path.stem, split_polyphony=split_polyphony))
            elif suffix in {".musicxml", ".xml", ".mxl"}:
                parsed = ("musicxml", import_musicxml(path, title=path.stem))
            else:
                parsed = ("ufdata", import_ufdata(path, title=path.stem))
            items.append(("score", parsed, path.name))
        else:
            audio_sources.append((path, path.name))
            audio_positions.append(index)
            items.append(None)
    copied = []
    try:
        copied = copy_audio_imports_to_uploads(audio_sources, uploads_dir)
        for position, audio_item in zip(audio_positions, copied, strict=False):
            items[position] = ("audio", audio_item, audio_item[1])
        with _project_mutation_lock(project_id):
            project = store_obj.get(project_id)
            result = place_imported_mixed_file_batch(project, [item for item in items if item is not None], start_ticks)
            save_and_notify(project)
    except Exception:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise
    for destination, _ in copied:
        notify_media(core_media_entry(destination), "created")
    return dumps({
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "file_results": result["file_results"],
        "files_imported": result["files_imported"],
        "vocal_tracks_imported": result["vocal_tracks_imported"],
        "vocal_notes_imported": result["vocal_notes_imported"],
        "instrumental_parts_imported": result["instrumental_parts_imported"],
        "instrumental_tracks_imported": result["instrumental_tracks_imported"],
        "instrumental_clips_imported": result["instrumental_clips_imported"],
        "audio_files_imported": result["audio_files_imported"],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    })


def import_audio_files_into_project(project_id: str, paths: list[str], start_ticks: int = 0, track_id: str = "") -> str:
    """Import one or more external audio files into a project arrangement.
    A single file may target an audio/accompaniment lane; multi-file batches require an
    empty-canvas drop and create one new audio track per file in order at the same
    file-zero tick. Files are copied into the durable BDF Studio media library, measured at
    the actual arrangement position through the destination tempo map, and placed
    atomically. Exact occupied-lane multi-file reuse/insertion remains undocumented.
    """
    store_obj = _store()
    uploads_dir = _uploads()
    sources = []
    for raw in paths:
        path = Path(raw)
        if not path.exists():
            raise ValueError(f"audio file does not exist: {path}")
        sources.append((path, path.name))
    copied = []
    try:
        copied = copy_audio_imports_to_uploads(sources, uploads_dir)
        with _project_mutation_lock(project_id):
            project = store_obj.get(project_id)
            result = place_imported_audio_file_batch(project, copied, track_id or None, start_ticks)
            save_and_notify(project)
    except Exception:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise
    for destination, _ in copied:
        notify_media(core_media_entry(destination), "created")
    return dumps({
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "file_results": result["file_results"],
        "files_imported": result["files_imported"],
    })


def place_media(project_id: str, media_name: str, start_ticks: int = 0, track_id: str | None = None) -> str:
    store_obj = _store()
    uploads_dir = _uploads()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track, clip = place_media_clip(store_obj, project, uploads_dir, media_name, start_ticks, track_id)
        notify_web(project)
    return dumps({"track": track.model_dump(mode="json"), "clip": clip.model_dump(mode="json")})


def update_media_organization(media_name: str, tags: list[str] | None = None, folders: list[str] | None = None, display_name: str | None = None) -> str:
    """Patch durable media-bin display alias/tags/folders, preserving omitted fields and clearing explicitly empty lists."""
    entry = update_media_organization_entry(_uploads(), media_name, tags, folders, display_name)
    notify_media(entry, "updated")
    return dumps(entry)


def rename_media(media_name: str, display_name: str = "") -> str:
    """Set or clear a stable media-bin display alias without renaming the source audio file."""
    entry = rename_media_entry(_uploads(), media_name, display_name)
    notify_media(entry, "updated")
    return dumps(entry)


def delete_media(media_name: str) -> str:
    entry = delete_media_file(_store(), _uploads(), media_name)
    notify_media(entry, "deleted")
    return dumps({"deleted": True, "media": entry})


def list_ai_instruments() -> str:
    """List the truthful optional Apache-2.0 MIDI-DDSP/URMP open neural instrument catalog."""
    return dumps({
        "backend": "midi-ddsp",
        "truth_boundary": "Apache-2.0 MIDI-DDSP/URMP open neural instrument synthesis",
        "instruments": [{"name": name, **meta} for name, meta in sorted(AI_INSTRUMENTS.items())],
    })


def create_ai_instrument(project_id: str, instrument_name: str, name: str = "") -> str:
    """Create an AI instrument track using the explicit open MIDI-DDSP backend (not ACE proprietary parity)."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = create_ai_instrument_track(project, instrument_name, name or None)
        save_and_notify(project)
    return dumps(track.model_dump(mode="json"))


def add_track(project_id: str, name: str, language: str = "zh", track_type: str = "vocal") -> str:
    try:
        typed = TrackType(str(track_type or "vocal"))
    except ValueError as exc:
        choices = ", ".join(item.value for item in TrackType)
        raise ValueError(f"unsupported track type '{track_type}'; choose one of: {choices}") from exc
    if str(language or "").strip().lower() not in _SUPPORTED_TRACK_LANGUAGES:
        raise ValueError(f"unsupported track language '{language}'; choose zh, en, ja, yue, mixed, or mixed-yue")
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = project.add_track(Track(name=name, type=typed, language=language))
        save_and_notify(project)
    return dumps(track.model_dump(mode="json"))


def update_track(project_id: str, track_id: str, patch: dict) -> str:
    """Update validated track metadata/mixer fields such as name, color, language, mute/solo, volume/pan, MIDI channel/program, or OpenUtau host mapping."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = editing.update_track(project, track_id, patch)
        save_and_notify(project)
    return dumps(track.model_dump(mode="json"))


def create_bus(project_id: str, name: str = "", color: str = "") -> str:
    """Create a validated mixer bus with an optional display name and #RRGGBB color."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        bus = editing.create_bus(project, name or None, color or None)
        save_and_notify(project)
    return dumps(bus.model_dump(mode="json"))


def update_bus(project_id: str, bus_id: str, patch: dict) -> str:
    """Atomically patch validated mixer-bus name/color/mute/volume/pan/output/sends fields."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        bus = editing.update_bus(project, bus_id, patch)
        save_and_notify(project)
    return dumps(bus.model_dump(mode="json"))


def delete_bus(project_id: str, bus_id: str) -> str:
    """Delete a mixer bus and clean direct-output/send references in the returned project."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        editing.delete_bus(project, bus_id)
        save_and_notify(project)
    return dumps({"deleted": True, "bus": bus_id, "project": project.model_dump(mode="json")})


def add_effect(project_id: str, target: str = "master", kind: str = "eq3") -> str:
    """Append a built-in insert to a track/bus id or the master chain (target='master')."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        effect = editing.add_effect(project, kind, None if target == "master" else target)
        save_and_notify(project)
    return dumps(effect.model_dump(mode="json"))


def update_effect(project_id: str, target: str, effect_id: str, patch: dict) -> str:
    """Patch insert settings, active/bypass state, or reorder_index on a track/bus/master chain."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        effect = editing.update_effect(project, effect_id, patch, None if target == "master" else target)
        save_and_notify(project)
    return dumps(effect.model_dump(mode="json"))


def delete_effect(project_id: str, target: str, effect_id: str) -> str:
    """Delete an insert effect from a track/bus id or the master chain (target='master')."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        editing.delete_effect(project, effect_id, None if target == "master" else target)
        save_and_notify(project)
    return dumps({"deleted": True, "effect": effect_id})


def list_fx_library() -> str:
    """List built-in insert metadata, persisted likes/recent usage, premade BDF Studio chains, and user-saved FX-chain presets."""
    return dumps(library_payload(library_root(_data_dir())))


def like_fx(effect_type: str, liked: bool = True) -> str:
    """Persistently like or unlike a built-in insert in the local shared FX library."""
    fx_root = library_root(_data_dir())
    set_effect_like(fx_root, effect_type, liked)
    notify_fx_library("like_updated", effect_type=effect_type)
    return dumps(library_payload(fx_root))


def save_fx_chain(project_id: str, target: str, name: str, effect_ids: list[str] | None = None) -> str:
    """Save selected ordered effects (or the whole target chain when effect_ids is omitted) as a local user FX-chain preset shared across projects."""
    project = _store().get(project_id)
    chain = chain_for_target(project, None if target == "master" else target)
    if effect_ids:
        wanted = set(effect_ids)
        chain = [effect for effect in chain if effect.id in wanted]
    preset = save_user_chain(library_root(_data_dir()), name, [effect.model_dump(mode="json") for effect in chain])
    notify_fx_library("chain_created", chain=preset)
    return dumps(preset)


def apply_fx_chain(project_id: str, target: str, chain_id: str) -> str:
    """Append a deep copy of a premade/user FX-chain preset with fresh effect ids to a track or master chain."""
    store_obj = _store()
    fx_root = library_root(_data_dir())
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        additions = apply_chain_to_project(project, None if target == "master" else target, chain_id, fx_root)
        save_and_notify(project)
    return dumps({"effects": [effect.model_dump(mode="json") for effect in additions]})


def rename_fx_chain(chain_id: str, name: str) -> str:
    """Rename a user-saved FX-chain preset."""
    chain = rename_user_chain(library_root(_data_dir()), chain_id, name)
    notify_fx_library("chain_renamed", chain=chain)
    return dumps(chain)


def delete_fx_chain(chain_id: str) -> str:
    """Delete a user-saved FX-chain preset without touching projects that already applied it."""
    delete_user_chain(library_root(_data_dir()), chain_id)
    notify_fx_library("chain_deleted", chain_id=chain_id)
    return dumps({"deleted": True, "chain": chain_id})


def configure_chord_track_tool(project_id: str, visible: bool | None = None, mute: bool | None = None, volume: float | None = None) -> str:
    """Configure the global Chord Track visibility, mute state, and volume."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        state = configure_chord_track(project, visible, mute, volume)
        save_and_notify(project)
    return dumps(state.model_dump(mode="json"))


def create_chord_clip(project_id: str, start_ticks: int = 0) -> str:
    """Create an ACE-style chord clip prefilled with four bounded default progression chords."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        clip = create_default_chord_clip(project, start_ticks)
        save_and_notify(project)
    return dumps(clip.model_dump(mode="json"))


def edit_chord_track(project_id: str, operation: str, clip_id: str, chord_id: str = "", after_chord_id: str = "", root: int | None = None, quality: str | None = None, bass_pc: int | None = None, duration_ticks: int = 0, loop_count: int = 0, start_ticks: int = 0, clear_bass: bool = False) -> str:
    """Atomically insert/update/resize/loop a chord or chord clip.

    operation is one of insert, update, resize-chord, resize-clip, loops, move, duplicate, or delete-clip.
    """
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        if operation == "insert":
            result = insert_chord_after(project, clip_id, after_chord_id or None)
        elif operation == "update":
            effective_bass = None if clear_bass else (bass_pc if bass_pc is not None else ...)
            result = update_chord_event(project, clip_id, chord_id, root, quality, effective_bass)
        elif operation == "resize-chord":
            result = resize_chord_event(project, clip_id, chord_id, duration_ticks)
        elif operation == "resize-clip":
            result = resize_chord_clip(project, clip_id, duration_ticks)
        elif operation == "loops":
            result = set_chord_clip_loops(project, clip_id, loop_count)
        elif operation == "move":
            result = move_chord_clip(project, clip_id, start_ticks)
        elif operation == "duplicate":
            result = duplicate_chord_clip(project, clip_id, start_ticks or None)
        elif operation == "delete-clip":
            deleted = delete_chord_clip(project, clip_id)
            save_and_notify(project)
            return dumps({"deleted": deleted})
        else:
            raise ValueError(f"unsupported chord operation: {operation}")
        save_and_notify(project)
    return dumps(result.model_dump(mode="json"))


def create_midi_track_tool(project_id: str, name: str = "MIDI Track") -> str:
    """Create a non-source General MIDI track for clip-based polyphonic MIDI editing."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = create_midi_track(project, name)
        save_and_notify(project)
    return dumps(track.model_dump(mode="json"))


def create_midi_clip_tool(project_id: str, track_id: str, start_ticks: int = 0, duration_ticks: int = 0, name: str = "MIDI Clip") -> str:
    """Create a General MIDI clip on a non-source MIDI track."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        clip = create_midi_clip(project, track_id, start_ticks, duration_ticks or None, name)
        save_and_notify(project)
    return dumps(clip.model_dump(mode="json"))


def edit_midi_clip(project_id: str, operation: str, clip_id: str, patch: dict | None = None, notes: list[dict] | None = None, target_track_id: str = "", start_ticks: int = 0, controller: str = "pitch_bend", points: list[dict] | None = None) -> str:
    """Atomically update, replace notes in, or delete a General MIDI clip.

    operation is one of update, notes, controllers, split, duplicate, paste, move, or delete. Notes are clip-local and may overlap
    polyphonically; they intentionally do not carry lyrics/phonemes.
    """
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        if operation == "update":
            result = update_midi_clip(project, clip_id, patch or {})
        elif operation == "notes":
            result = replace_midi_clip_notes(project, clip_id, notes or [])
        elif operation == "controllers":
            result = replace_midi_clip_controller_curve(project, clip_id, controller, points or [])
        elif operation == "split":
            split_ticks = int((patch or {}).get("split_ticks", 0))
            first, second = split_midi_clip(project, clip_id, split_ticks)
            save_and_notify(project)
            return dumps({"first": first.model_dump(mode="json"), "second": second.model_dump(mode="json")})
        elif operation == "duplicate":
            result = duplicate_midi_clip(project, clip_id)
        elif operation == "paste":
            clip, type_conversion = paste_midi_clip(project, clip_id, target_track_id, start_ticks)
            save_and_notify(project)
            return dumps({"clip": clip.model_dump(mode="json"), "type_conversion": type_conversion})
        elif operation == "move":
            clip, type_conversion = move_midi_clip(project, clip_id, target_track_id, start_ticks)
            save_and_notify(project)
            return dumps({"clip": clip.model_dump(mode="json"), "type_conversion": type_conversion})
        elif operation == "delete":
            deleted = delete_midi_clip(project, clip_id)
            save_and_notify(project)
            return dumps({"deleted": deleted})
        else:
            raise ValueError(f"unsupported MIDI clip operation: {operation}")
        save_and_notify(project)
    return dumps(result.model_dump(mode="json"))


def import_midi_clips_tool(project_id: str, path: str, track_id: str = "", start_ticks: int = 0) -> str:
    """Import a MIDI file as General MIDI clips into an existing project at a tick position.

    Without track_id, one new MIDI track is created per source track; with track_id,
    source clips merge onto that MIDI/AI-instrument track. Destination tempo remains authoritative.
    """
    imported = import_midi(Path(path), title=Path(path).stem, general_midi=True)
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = place_imported_midi_project(project, imported, track_id or None, start_ticks)
        save_and_notify(project)
    return dumps({
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    })


def import_vocal_midi_into_project(project_id: str, path: str, track_id: str = "", start_ticks: int = 0, split_polyphony: bool = False) -> str:
    """Import a MIDI file as vocal score tracks into an existing project.

    With split_polyphony=true, overlapping channel content is split into deterministic
    monophonic melody tracks using BDF Studio's documented lowest-free chronological lane
    interpretation. File tick zero maps to start_ticks and destination tempo remains authoritative.
    """
    imported = import_midi(Path(path), title=Path(path).stem, split_polyphony=split_polyphony)
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = place_imported_vocal_midi_project(project, imported, track_id or None, start_ticks)
        save_and_notify(project)
    return dumps({
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "track_results": result["track_results"],
        "vocal_tracks_imported": result["vocal_tracks_imported"],
        "vocal_notes_imported": result["vocal_notes_imported"],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    })


def import_musicxml_into_project(project_id: str, path: str, track_id: str = "", start_ticks: int = 0, lyric_verse: str = "") -> str:
    """Import vocal and instrumental MusicXML parts into a project at an arrangement position.

    This bounded arrangement placement accepts .musicxml/.xml/.mxl files. Vocal parts
    become durable vocal clips and instrumental parts become General MIDI clips. Vocal
    targets receive the first vocal part; instrumental-only files may merge onto one
    MIDI/AI-instrument target; mixed files may target vocal lanes or empty canvas, while
    mixed drops onto MIDI-capable targets fail loudly. Otherwise new tracks are appended
    vocal-first because ACE does not document exact cross-type ordering. File tick zero
    maps to start_ticks and destination tempo remains authoritative. In the result,
    instrumental_parts_imported counts source instrumental parts, while
    instrumental_tracks_imported counts touched destination tracks after any merge.
    """
    imported = import_musicxml(Path(path), title=Path(path).stem, lyric_verse=lyric_verse or None)
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = place_imported_musicxml_project(project, imported, track_id or None, start_ticks)
        save_and_notify(project)
    return dumps({
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "track_results": result["track_results"],
        "vocal_tracks_imported": result["vocal_tracks_imported"],
        "vocal_notes_imported": result["vocal_notes_imported"],
        "instrumental_parts_imported": result["instrumental_parts_imported"],
        "instrumental_tracks_imported": result["instrumental_tracks_imported"],
        "instrumental_clips_imported": result["instrumental_clips_imported"],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    })


def import_vocal_musicxml_into_project(project_id: str, path: str, track_id: str = "", start_ticks: int = 0) -> str:
    """Backward-compatible alias for import_musicxml_into_project."""
    return import_musicxml_into_project(project_id, path, track_id, start_ticks)


def edit_instrument_unison(project_id: str, operation: str, track_id: str, enabled: bool | None = None, offset_ms: float | None = None, spread: float | None = None, instrument_name: str = "", layer_id: str = "", gain: float = 1.0, patch: dict | None = None, direction: int = 1) -> str:
    """Atomically edit truthful AI-instrument Unison settings/layers.

    operation is configure, add, update, duplicate, delete, or reorder. Layers are
    independently synthesized open MIDI-DDSP instruments; Offset/Spread use explicit
    bounded BDF Studio approximations because ACE internals/ranges are undocumented.
    """
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        if operation == "configure":
            result = configure_instrument_unison(project, track_id, enabled, offset_ms, spread)
        elif operation == "add":
            result = add_instrument_unison_layer(project, track_id, instrument_name or None, gain)
        elif operation == "update":
            result = update_instrument_unison_layer(project, track_id, layer_id, patch or {})
        elif operation == "duplicate":
            result = duplicate_instrument_unison_layer(project, track_id, layer_id)
        elif operation == "delete":
            delete_instrument_unison_layer(project, track_id, layer_id)
            result = {"deleted": True, "layer_id": layer_id}
        elif operation == "reorder":
            reorder_instrument_unison_layer(project, track_id, layer_id, direction)
            result = {"reordered": True, "layer_id": layer_id}
        else:
            raise ValueError(f"unsupported instrument unison operation: {operation}")
        save_and_notify(project)
    return dumps(result if isinstance(result, dict) else result.model_dump(mode="json"))


def edit_video_track(project_id: str, operation: str, visible: bool | None = None, mute: bool | None = None, solo: bool | None = None, volume: float | None = None, path: str = "", start_ticks: int = 0, patch_json: str = "{}", scale: float | None = None, offset_x: float | None = None, offset_y: float | None = None, fade_in_ms: int | None = None, fade_out_ms: int | None = None) -> str:
    """Atomically configure/import/replace/update/detach/reattach the single documented global Video Track segment."""
    store_obj = _store()
    uploads = _uploads()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        if operation == "configure":
            result = configure_video_track(project, visible, mute, solo, volume).model_dump(mode="json")
        elif operation == "import":
            result = import_video_clip(project, Path(path), uploads, start_ticks).model_dump(mode="json")
        elif operation == "replace":
            result = replace_video_clip(project, Path(path), uploads).model_dump(mode="json")
        elif operation == "update":
            patch = json.loads(patch_json)
            patch.update({key: value for key, value in {
                "scale": scale,
                "offset_x": offset_x,
                "offset_y": offset_y,
                "fade_in_ms": fade_in_ms,
                "fade_out_ms": fade_out_ms,
            }.items() if value is not None})
            result = update_video_clip(project, patch).model_dump(mode="json")
        elif operation == "detach-audio":
            result = detach_video_audio(project, uploads).model_dump(mode="json")
        elif operation == "reattach-audio":
            result = reattach_video_audio(project).model_dump(mode="json")
        else:
            raise ValueError(f"unsupported video operation: {operation}")
        save_and_notify(project)
    return dumps(result)


def external_plugin_capabilities() -> str:
    """Report optional native VST3/AU host availability and honest limitations."""
    from bdf_studio.engines.plugins import plugin_capabilities

    return dumps(plugin_capabilities())


def scan_external_plugins(paths_json: str = "[]") -> str:
    """Scan validated VST3/AU directories and return typed descriptors plus structured errors."""
    from bdf_studio.engines.plugins import scan_plugin_directories

    paths = json.loads(paths_json or "[]")
    if not isinstance(paths, list) or len(paths) > 12 or not all(isinstance(item, str) for item in paths):
        raise ValueError("paths_json must be a JSON array of at most 12 directory strings")
    return dumps(scan_plugin_directories(paths or None))


def _external_plugin_owner_ref(project, owner: str, owner_id: str) -> str | None:
    if owner == "master":
        return None
    if not owner_id:
        raise ValueError(f"owner_id is required for {owner} plugin inserts")
    if owner == "track":
        project.track(owner_id)
    elif owner == "bus":
        project.bus(owner_id)
    else:
        raise ValueError("owner must be track, bus, or master")
    return owner_id


def add_external_plugin_effect(project_id: str, plugin_path: str, owner: str = "master", owner_id: str = "", plugin_name: str = "") -> str:
    """Inspect and mount a native audio-effect plugin on a track, bus, or master chain."""
    from bdf_studio.core.editing import add_external_plugin_effect as add_plugin_effect
    from bdf_studio.engines.plugins import inspect_plugin_isolated

    store_obj = _store()
    snapshot = store_obj.get(project_id)
    owner_check = _external_plugin_owner_ref(snapshot, owner, owner_id)
    if owner == "track" and owner_check is not None:
        target_track = snapshot.track(owner_check)
        if target_track.frozen is not None:
            from bdf_studio.core.freeze import FrozenTrackLockError

            raise FrozenTrackLockError(f"track '{target_track.name}' is frozen; unfreeze it before adding plugins")
    descriptor = inspect_plugin_isolated(plugin_path, plugin_name=plugin_name or None)
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        owner_ref = _external_plugin_owner_ref(project, owner, owner_id)
        result = add_plugin_effect(project, descriptor, owner_ref).model_dump(mode="json")
        save_and_notify(project)
    return dumps(result)


def set_external_plugin_parameter(project_id: str, effect_id: str, name: str, value_json: str) -> str:
    """Atomically update one persisted native-plugin parameter snapshot value."""
    from bdf_studio.core.editing import locate_effect, update_effect

    try:
        value = json.loads(value_json)
    except Exception:
        value = value_json
    if not isinstance(value, (bool, int, float, str)):
        raise ValueError("plugin parameter value must be a boolean, number, or string")
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        _owner_kind, owner_ref, _effect = locate_effect(project, effect_id)
        result = update_effect(project, effect_id, {"plugin_parameters": {str(name): value}}, owner_ref).model_dump(mode="json")
        save_and_notify(project)
    return dumps(result)


def configure_vocal_unison(project_id: str, track_id: str, enabled: bool | None = None, offset_ms: float | None = None, spread: float | None = None) -> str:
    """Configure documented vocal Unison state; Offset/Spread are BDF Studio bounded approximations because ACE exact internals are undocumented."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = configure_unison(project, track_id, enabled, offset_ms, spread)
        save_and_notify(project)
    return dumps(track.model_dump(mode="json"))


def edit_vocal_unison(project_id: str, track_id: str, operation: str, unison_voice_id: str = "", voice_id: str = "zero-shot-reference", reference_voice_path: str | None = None, gain: float = 1.0, patch_json: str = "{}", direction: int = 1) -> str:
    """Atomically add/update/delete/reorder vocal Unison voice layers."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        if operation == "add":
            result = add_unison_voice(project, track_id, voice_id, reference_voice_path, gain).model_dump(mode="json")
        elif operation == "update":
            result = update_unison_voice(project, track_id, unison_voice_id, json.loads(patch_json)).model_dump(mode="json")
        elif operation == "duplicate":
            result = duplicate_unison_voice(project, track_id, unison_voice_id).model_dump(mode="json")
        elif operation == "delete":
            delete_unison_voice(project, track_id, unison_voice_id)
            result = {"deleted": True, "unison_voice_id": unison_voice_id}
        elif operation == "reorder":
            reorder_unison_voice(project, track_id, unison_voice_id, direction)
            result = {"reordered": True, "unison_voice_id": unison_voice_id}
        else:
            raise ValueError(f"unsupported unison operation: {operation}")
        save_and_notify(project)
    return dumps(result)


def create_vocal_doubles(project_id: str, track_id: str, count: int = 2, similarity: float = 87.5, randomize_user_pitch: bool = False, seed: int | None = None) -> str:
    """Create deterministic editable vocal-double tracks with documented similarity/pitch humanization; exact ACE count/pan/random distribution is undocumented, so this is a bounded BDF Studio interpretation."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        tracks = editing.create_vocal_doubles(project, track_id, count, similarity, randomize_user_pitch, seed)
        save_and_notify(project)
    return dumps({"tracks": [track.model_dump(mode="json") for track in tracks]})


def list_harmony_modes() -> str:
    """List supported deterministic harmony modes and fallback scale types before creating harmony."""
    return dumps(harmony_catalog())


def create_harmony(project_id: str, track_id: str, mode: str, delay_ticks: int = 0, volume: float = 0.65, scale_root: int = 0, scale_type: str = "major", name: str | None = None) -> str:
    """Create one deterministic editable harmony vocal track using chord-scale context or the explicit fallback scale."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = create_harmony_track(project, track_id, mode, delay_ticks, volume, scale_root, scale_type, name)
        save_and_notify(project)
    return dumps({"tracks": [track.model_dump(mode="json")]})


def list_pronunciation_candidates(lyric: str, language: str) -> str:
    """List real pypinyin/pycantonese dictionary pronunciation candidates for one Han lyric."""
    return dumps({"candidates": pronunciation_candidates(lyric, language)})


def apply_note_pronunciation(project_id: str, track_id: str, note_id: str, syllable: str) -> str:
    """Apply a dictionary-attested syllable-level Mandarin/Cantonese pronunciation override."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        note = apply_pronunciation_override(project, track_id, note_id, syllable)
        save_and_notify(project)
    return dumps(pronunciation_payload(note))


def apply_manual_phonemes(project_id: str, track_id: str, note_id: str, symbols: list[str]) -> str:
    """Apply arbitrary validated manual phoneme symbols timed against the exact project note duration."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        note = apply_manual_phoneme_override(project, track_id, note_id, symbols)
        save_and_notify(project)
    return dumps({"note": note.model_dump(mode="json")})


def reset_note_pronunciation(project_id: str, track_id: str, note_id: str) -> str:
    """Clear a note's manual pronunciation override so automatic lyric tokenization is used."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        note = reset_pronunciation_override(project, track_id, note_id)
        save_and_notify(project)
    return dumps(pronunciation_payload(note))


def duplicate_track(project_id: str, track_id: str, name: str | None = None) -> str:
    """Duplicate a track with fresh note/clip/breath ids; source media paths are shared but render provenance is not faked."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = editing.duplicate_track(project, track_id, name)
        save_and_notify(project)
    return dumps(track.model_dump(mode="json"))


def delete_track(project_id: str, track_id: str) -> str:
    """Delete a track object without deleting underlying media/render files."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        editing.delete_track(project, track_id)
        save_and_notify(project)
    return dumps({"deleted": True, "track_id": track_id})


def reorder_track(project_id: str, track_id: str, index: int) -> str:
    """Move a track to an exact zero-based arrangement index."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = editing.reorder_track(project, track_id, index)
        save_and_notify(project)
    return dumps({"track": track.model_dump(mode="json"), "order": [item.id for item in project.tracks]})


def add_note(project_id: str, track_id: str, start_ticks: int, duration_ticks: int, pitch: int, lyric: str, velocity: int = 90) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        note = editing.add_notes(
            project,
            track_id,
            [{"start_ticks": start_ticks, "duration_ticks": duration_ticks, "pitch": pitch, "lyric": lyric, "velocity": velocity}],
        )[0]
        save_and_notify(project)
    return dumps(note.model_dump(mode="json"))


def validate_project(project_id: str) -> str:
    """Validate/prepare project note phonemes and return per-track note/absolute-anchor counts."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result, changed = editing.validate_project_summary(project)
        if changed:
            save_and_notify(project)
    return dumps(result)


def transpose_track(project_id: str, track_id: str, semitones: int) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = project.track(track_id)
        mapping = transpose_notes_preserve_intervals(track.notes, semitones)
        lookup = dict(mapping)
        for note in track.notes:
            note.pitch = lookup[note.id]
        editing.transpose_track_pitch_automation(track, semitones)
        save_and_notify(project)
    return dumps({"updated": len(mapping), "intervals": "preserved"})


def _notify_project_id_locked(project_id: str) -> None:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        notify_web(store_obj.get(project_id))


async def _notify_web_async(project: Any) -> None:
    if project is None:
        return
    project_id = getattr(project, "id", None)
    if project_id:
        def _notify_under_lock() -> None:
            store_obj = _store()
            with _project_mutation_lock(project_id):
                try:
                    latest = store_obj.get(project_id)
                except KeyError:
                    latest = project
                notify_web(latest)

        await asyncio.to_thread(_notify_under_lock)
        return
    await asyncio.to_thread(notify_web, project)


async def _notify_project_id_async(project_id: str) -> None:
    await asyncio.to_thread(_notify_project_id_locked, project_id)


async def render_vocal(project_id: str, track_id: str) -> str:
    from bdf_studio.core.freeze import FrozenTrackLockError

    snapshot = await asyncio.to_thread(_store().get, project_id)
    track = snapshot.track(track_id)
    if track.frozen is not None:
        raise FrozenTrackLockError(f"track '{track.name}' is frozen; unfreeze it before rendering")
    service = _render_service()
    job = await asyncio.to_thread(service.create_job, project_id, RenderMode.SVS_SCORE, track_id)
    result = await _await_mcp_render(service.run_vocal_render(job.id), job)
    await _notify_project_id_async(project_id)
    return dumps(await render_job_payload(result))


def get_rendered_f0(project_id: str, track_id: str) -> str:
    """Read measured F0 for a fresh assembled vocal render or independent clip mix without mutating project state."""
    project = _store().get(project_id)
    track = project.track(track_id)
    return dumps(rendered_f0_payload(project, track, _render_service().render_root / project_id / "vocal_independent_mixes"))


async def vocal2bgm(project_id: str, source_audio: str = "", caption: str = "professional instrumental accompaniment", track_id: str = "", clip_id: str = "", music_track_classes: list[str] | None = None) -> str:
    service = _render_service()
    job = await asyncio.to_thread(service.create_job, project_id, RenderMode.VOCAL2BGM, track_id or None, source_audio=source_audio or None, caption=caption, clip_id=clip_id or None, music_track_classes=music_track_classes)
    result = await _await_mcp_render(service.run_music_generation(job.id, source_audio, caption), job)
    await _notify_project_id_async(project_id)
    return dumps(result.model_dump(mode="json"))


async def instrument_layer(project_id: str, music_track: str, source_audio: str = "", caption: str = "musically coherent instrument layer", track_id: str = "", clip_id: str = "", start_s: float | None = None, end_s: float | None = None, lyrics: str = "") -> str:
    """Generate one isolated ACE-Step lego layer, optionally anchored to an arrangement time selection; vocals/backing_vocals require lyrics."""
    service = _render_service()
    job = await asyncio.to_thread(service.create_job, project_id, RenderMode.INSTRUMENT_LAYER, track_id or None, source_audio=source_audio or None, caption=caption, lyrics=lyrics, start_s=start_s, end_s=end_s, clip_id=clip_id or None, music_track=music_track)
    result = await _await_mcp_render(service.run_music_generation(job.id, source_audio, caption), job)
    await _notify_project_id_async(project_id)
    return dumps(result.model_dump(mode="json"))


async def add_layer_candidates(project_id: str, layer_type: str, caption: str, start_s: float, end_s: float, use_full_project_context: bool = False, candidate_count: int = 1, lyrics: str = "", custom_instrument: str = "") -> str:
    """Generate one or more durable uncommitted Add a Layer candidates from project master context."""
    service = _render_service()
    jobs = await service.create_add_layer_candidate_jobs_async(
        project_id,
        layer_type,
        caption,
        float(start_s),
        float(end_s),
        bool(use_full_project_context),
        int(candidate_count),
        lyrics,
        custom_instrument,
    )

    async def _run_batch():
        batch_results = []
        for job in jobs:
            res = await service.run_music_generation(job.id, job.source_audio, job.caption)
            batch_results.append(res.model_dump(mode="json"))
        return batch_results

    results = await _await_mcp_render(_run_batch(), *jobs)
    await _notify_project_id_async(project_id)
    return dumps({"candidate_group_id": jobs[0].candidate_group_id if jobs else "", "jobs": results})


async def commit_add_layer_candidate(job_id: str) -> str:
    """Explicitly place one completed uncommitted Add a Layer candidate on a new accompaniment track."""
    result = await asyncio.to_thread(_render_service().commit_add_layer_candidate, job_id)
    await _notify_web_async(result["project"])
    return dumps({
        "job": result["job"].model_dump(mode="json"),
        "track": result["track"].model_dump(mode="json"),
        "clip": result["clip"].model_dump(mode="json"),
        "already_committed": bool(result["already_committed"]),
    })


async def extract_stem(project_id: str, music_track: str, source_audio: str = "", track_id: str = "", clip_id: str = "") -> str:
    """Extract one isolated ACE-Step stem from project or uploaded source audio."""
    service = _render_service()
    job = await asyncio.to_thread(service.create_job, project_id, RenderMode.EXTRACT_STEM, track_id or None, source_audio=source_audio or None, caption="", clip_id=clip_id or None, music_track=music_track)
    result = await _await_mcp_render(service.run_music_generation(job.id, source_audio, ""), job)
    await _notify_project_id_async(project_id)
    return dumps(await render_job_payload(result))


async def cover_generate(project_id: str, source_audio: str = "", caption: str = "faithful musical cover", cover_strength: float = 1.0, track_id: str = "", clip_id: str = "", lyrics: str = "") -> str:
    """Generate a full-length ACE-Step cover from project or uploaded source audio."""
    service = _render_service()
    job = await asyncio.to_thread(service.create_job, project_id, RenderMode.COVER, track_id or None, source_audio=source_audio or None, caption=caption, lyrics=lyrics, clip_id=clip_id or None, cover_strength=cover_strength)
    result = await _await_mcp_render(service.run_music_generation(job.id, source_audio, caption), job)
    await _notify_project_id_async(project_id)
    return dumps(result.model_dump(mode="json"))


async def text2music(project_id: str, caption: str, duration_seconds: float, arrangement_start_ticks: int = 0, lyrics: str = "") -> str:
    """Generate an ACE-Step text2music clip in the arrangement; optional lyrics create a lyric-guided song, while empty/[Instrumental] remains instrumental."""
    service = _render_service()
    job = await asyncio.to_thread(service.create_job, project_id, RenderMode.TEXT2MUSIC, caption=caption, lyrics=lyrics, duration_seconds=duration_seconds, arrangement_start_ticks=arrangement_start_ticks)
    result = await _await_mcp_render(service.run_music_generation(job.id, None, caption), job)
    await _notify_project_id_async(project_id)
    return dumps(result.model_dump(mode="json"))


def list_sound_pool(project_id: str) -> str:
    """List durable per-project Sound Generator history entries; no cloud/community catalog is implied."""
    project = _store().get(project_id)
    entries = sorted(load_pool_index(pool_root(_data_dir(), project.id)), key=lambda entry: float(entry.get("created_at") or 0.0), reverse=True)
    return json.dumps({"entries": entries}, ensure_ascii=False)


def rename_sound_pool_entry(project_id: str, entry_id: str, name: str) -> str:
    """Rename one durable Sound Generator history entry with bounded validation."""
    project = _store().get(project_id)
    entry = rename_pool_entry(pool_root(_data_dir(), project.id), entry_id, name)
    notify_sound_pool({"project_id": project.id, "action": "renamed", "entry": entry, "entry_id": entry["id"]})
    return json.dumps({"entry": entry}, ensure_ascii=False)


def delete_sound_pool_entry(project_id: str, entry_id: str) -> str:
    """Delete one Sound Generator history entry without affecting arrangement clips already copied into uploads."""
    project = _store().get(project_id)
    delete_pool_entry(pool_root(_data_dir(), project.id), entry_id)
    notify_sound_pool({"project_id": project.id, "action": "deleted", "entry_id": entry_id})
    return json.dumps({"deleted": True}, ensure_ascii=False)


def place_sound_pool_entry(project_id: str, entry_id: str, arrangement_start_ticks: int, track_id: str = "") -> str:
    """Reuse one pool entry as measured arrangement audio without regeneration."""
    store_obj = _store()
    data_dir = _data_dir()
    uploads_dir = _uploads()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        placement = place_pool_entry_in_project(project, data_dir, uploads_dir, entry_id, arrangement_start_ticks, track_id or None)
        save_and_notify(project)
    for destination, _ in placement["copied"]:
        notify_media(core_media_entry(destination), "created")
    result = placement["result"]
    return json.dumps({
        "project": {"id": project.id, "title": project.title, "updated_at": project.updated_at, "track_count": len(project.tracks)},
        "track_ids": [track.id for track in result["tracks"]],
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "entry": placement["entry"],
    }, ensure_ascii=False)


async def sound_generate(project_id: str, start_s: float, end_s: float, prompt: str, reference_audio: str = "", pitch: float = 0.0, loudness: float = 1.0, loop_ready: bool = False, loop_crossfade_ms: float = 250.0) -> str:
    """Generate a bounded local sound-effect/ambience approximation inside an arrangement time selection.

    This uses the real local ACE-Step music model (text2music, or cover conditioning for one
    reference up to 30 seconds/10 MB), then real pitch/loudness postprocessing. It is not
    SeedAudio or ElevenLabs sound-effect model parity.
    """
    service = _render_service()
    job = await asyncio.to_thread(
        service.create_job,
        project_id,
        RenderMode.SOUND_GENERATE,
        source_audio=reference_audio or None,
        caption=prompt,
        start_s=start_s,
        end_s=end_s,
        sound_pitch_shift=pitch,
        sound_loudness=loudness,
        sound_loop_ready=loop_ready,
        sound_loop_crossfade_ms=loop_crossfade_ms,
    )
    result = await _await_mcp_render(service.run_music_generation(job.id, job.source_audio, prompt, start_s, end_s), job)
    await _notify_project_id_async(project_id)
    if result.status.value == "completed":
        await asyncio.to_thread(notify_generated_sound_pool_entry, project_id, job.id)
    return dumps(result.model_dump(mode="json"))


def parse_speech_storyboard(project_id: str, script: str, voice: str = "en_US-lessac-medium") -> str:
    """Parse an @piper-voice script into default validated storyboard rows without mutating project state."""
    _store().get(project_id)
    return json.dumps({"rows": storyboard_rows_from_script(script, voice)}, ensure_ascii=False)


def get_speech_storyboard(project_id: str) -> str:
    """Read the durable per-project speech storyboard table."""
    project = _store().get(project_id)
    return json.dumps({"rows": load_speech_storyboard_rows(_data_dir(), project.id)}, ensure_ascii=False)


def set_speech_storyboard(project_id: str, rows: list[dict]) -> str:
    """Replace the durable per-project speech storyboard after strict row validation."""
    project = _store().get(project_id)
    saved = save_speech_storyboard_rows(_data_dir(), project.id, rows)
    notify_speech_storyboard(project.id, saved)
    return json.dumps({"rows": saved}, ensure_ascii=False)


async def preview_speech_line(project_id: str, text: str, output_path: str, voice: str = "en_US-lessac-medium", speed: float = 1.0, pitch: float = 0.0) -> str:
    """Render one validated Speech Storyboard row independently to an explicit local WAV path without creating a job or arrangement clip."""
    validated_output = _validate_mcp_export_output_path(output_path, {".wav"}, "speech preview")
    await asyncio.to_thread(_store().get, project_id)
    payload = await asyncio.to_thread(synthesize_speech_line_preview, _render_service().speech_engine, str(validated_output), voice, text, speed, pitch)
    return dumps(payload)


async def speech_generate(project_id: str, arrangement_start_ticks: int, script: str = "", voice: str = "en_US-lessac-medium", speed: float = 1.0, pitch: float = 0.0, loudness: float = 1.0, speech_rows: list[dict] | None = None) -> str:
    """Generate bounded local speech with real open Piper neural TTS at an arrangement tick.

    Explicit @piper-voice mentions switch among up to four curated voices. This is not
    SeedAudio/ElevenLabs speech-model, voice-cloning, or proprietary stability-control parity.
    """
    service = _render_service()
    job = await asyncio.to_thread(
        service.create_job,
        project_id,
        RenderMode.SPEECH_GENERATE,
        caption=script,
        arrangement_start_ticks=arrangement_start_ticks,
        speech_rows=speech_rows,
        speech_voice=voice,
        speech_speed=speed,
        speech_pitch=pitch,
        speech_loudness=loudness,
    )
    result = await _await_mcp_render(service.run_music_generation(job.id, None, script), job)
    await _notify_project_id_async(project_id)
    return dumps(result.model_dump(mode="json"))


def get_video_composer(project_id: str) -> str:
    """Read durable local Video Composer sessions and message history without mutating the project."""
    project = _store().get(project_id)
    return dumps({"sessions": video_composer_sessions(project)})


def create_video_composer_session(project_id: str, title: str = "") -> str:
    """Create one empty durable Video Composer scoring session without creating a render job."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        if project.video_track.clip is None:
            raise ValueError("Video Composer requires an imported video")
        session = create_video_composer_session_record(project, title)
        save_and_notify(project)
    return dumps(session)


async def video_compose_music(project_id: str, prompt: str, session_id: str = "", use_loop: bool = False, session_title: str = "", backend: str = "auto") -> str:
    """Score the project video with measurable local visual signals plus real ACE-Step or ACE Music v1 Flash text2music.

    This is music-only: BDF Studio does not fake proprietary semantic frame understanding or
    third-party sound-effect generation. Pass an existing session_id to refine within that
    session; omit it to create a new session.
    """
    store_obj = _store()
    service = _render_service()
    snapshot = await asyncio.to_thread(store_obj.get, project_id)
    sessions = video_composer_sessions(snapshot)
    existing_session = next((item for item in sessions if item.get("id") == session_id), None) if session_id else None
    if session_id and existing_session is None:
        raise KeyError("video composer session not found")
    prior_prompts = [message.get("text", "") for message in (existing_session or {}).get("messages", []) if message.get("role") == "user"]
    prepared = await asyncio.to_thread(
        prepare_video_music_scoring,
        snapshot,
        prompt,
        use_loop,
        prior_prompts,
        backend=backend,
        flash_client=service.flash_client,
    )
    job = await asyncio.to_thread(
        service.create_job,
        project_id,
        RenderMode.TEXT2MUSIC,
        caption=prepared["caption"],
        duration_seconds=prepared["duration_seconds"],
        arrangement_start_ticks=prepared["start_ticks"],
        music_backend=backend,
    )
    def _commit_video_session():
        with _project_mutation_lock(project_id):
            fresh = store_obj.get(project_id)
            if session_id:
                if not any(item.get("id") == session_id for item in fresh.metadata.get("video_composer_sessions", [])):
                    return None, None
                actual_session_id = session_id
            else:
                actual_session_id = create_video_composer_session_record(fresh, session_title)["id"]
            rec = record_video_composer_generation(fresh, actual_session_id, prompt, prepared, job.id)
            save_and_notify(fresh)
            return fresh, rec

    try:
        fresh, session = await asyncio.to_thread(_commit_video_session)
    except Exception:
        try:
            await asyncio.to_thread(service.cancel_job, job.id)
        except Exception:
            pass
        raise
    if fresh is None:
        try:
            await asyncio.to_thread(service.cancel_job, job.id)
        except Exception:
            pass
        raise KeyError("video composer session not found")
    result = await _await_mcp_render(service.run_music_generation(job.id, None, prepared["caption"]), job)
    await _notify_project_id_async(project_id)
    return dumps({"session": session, "job": result.model_dump(mode="json"), "analysis": prepared["analysis"], "caption": prepared["caption"]})


def analyze_music_enhancement(project_id: str, start_s: float, end_s: float) -> str:
    """Read-only preview of the exact BPM/key conditioning enhancement generation would inject; creates no job and mutates no project."""
    return dumps(_render_service().analyze_music_enhancement_selection(project_id, start_s, end_s))


async def music_enhance(project_id: str, start_s: float, end_s: float, caption: str, lyrics: str = "", consistency: float | None = None, key_override: str = "", music_backend: str = "auto") -> str:
    """Enhance the exact audible master inside an arrangement selection with ACE-Step cover conditioning or ACE Music v1 Flash, project BPM and detected/overridden key injected. Completion is non-mutating; use commit_enhancement to place the result."""
    service = _render_service()
    job = await service.create_music_enhancement_job_async(project_id, start_s, end_s, caption, lyrics, consistency, key_override, music_backend=music_backend)
    result = await _await_mcp_render(service.run_music_generation(job.id, job.source_audio, caption, start_s, end_s), job)
    await _notify_project_id_async(project_id)
    return dumps(result.model_dump(mode="json"))


async def commit_enhancement(job_id: str, placement: str = "new_track") -> str:
    """Explicitly place one completed uncommitted enhancement as a new comparison track or as an atomic replacement of the original selection content."""
    result = await asyncio.to_thread(_render_service().commit_enhancement, job_id, placement)
    await _notify_web_async(result["project"])
    payload = {
        "job": result["job"].model_dump(mode="json"),
        "track": result["track"].model_dump(mode="json"),
        "clip": result["clip"].model_dump(mode="json"),
        "already_committed": bool(result["already_committed"]),
    }
    if result.get("replacement") is not None:
        payload["replacement"] = result["replacement"]
    return dumps(payload)


async def repaint(project_id: str, source_audio: str, start_s: float, end_s: float, caption: str = "", clip_id: str = "", lyrics: str = "", repaint_strength: float | None = None) -> str:
    """Repaint an arrangement-selected source region with optional target lyrics and consistency strength."""
    service = _render_service()
    job = await asyncio.to_thread(service.create_job, project_id, RenderMode.REPAINT, source_audio=source_audio, caption=caption, lyrics=lyrics, start_s=start_s, end_s=end_s, clip_id=clip_id or None, repaint_strength=repaint_strength)
    result = await _await_mcp_render(service.run_music_generation(job.id, source_audio, caption, start_s, end_s), job)
    await _notify_project_id_async(project_id)
    return dumps(result.model_dump(mode="json"))


async def separate_stems(project_id: str, source_audio: str = "", clip_id: str = "") -> str:
    service = _render_service()
    job = await asyncio.to_thread(service.create_job, project_id, RenderMode.SEPARATE, source_audio=source_audio or None, clip_id=clip_id or None)
    result = await _await_mcp_render(service.run_separation(job.id, source_audio), job)
    await _notify_project_id_async(project_id)
    return dumps(await render_job_payload(result))


async def svc_convert(project_id: str, source_audio: str, reference_voice: str, clip_id: str = "", pitch_shift: int = 0, auto_shift: bool = False) -> str:
    """Convert source audio into a reference voice, optionally transposing by manual semitones or automatic median-F0 key matching."""
    service = _render_service()
    job = await asyncio.to_thread(service.create_job, project_id, RenderMode.SVC, source_audio=source_audio, reference_voice=reference_voice, clip_id=clip_id or None, pitch_shift=pitch_shift, auto_shift=auto_shift)
    result = await _await_mcp_render(service.run_svc(job.id, source_audio, reference_voice), job)
    await _notify_project_id_async(project_id)
    return dumps(await render_job_payload(result))


def list_render_jobs() -> str:
    """List newest-first validated render jobs from the shared durable ledger without mutating queue state."""
    jobs = sorted(_render_service().load_jobs_snapshot().values(), key=lambda job: job.created_at, reverse=True)
    return dumps([job.model_dump(mode="json") for job in jobs])


def get_render_job(job_id: str) -> str:
    """Read one render job from a fresh shared durable ledger snapshot."""
    job = _render_service().load_jobs_snapshot().get(job_id)
    if job is None:
        raise ValueError(f"render job not found: {job_id}")
    return dumps(job.model_dump(mode="json"))


def cancel_render_job(job_id: str) -> str:
    """Cancel a queued render job or terminate a running engine subprocess when possible."""
    service = _render_service()
    owned_here = (
        job_id in getattr(service, "_cancel_tokens", {})
        or job_id in getattr(service, "_enqueued_jobs", set())
    )
    if owned_here and job_id in service.jobs:
        return dumps(service.cancel_job(job_id).model_dump(mode="json"))
    try:
        import urllib.error
        import urllib.parse
        import urllib.request

        encoded_job_id = urllib.parse.quote(str(job_id), safe="")
        request = urllib.request.Request(f"{loopback_server_base_url()}/api/jobs/{encoded_job_id}/cancel", data=b"{}", headers=loopback_request_headers(), method="POST")
        with urllib.request.urlopen(request, timeout=1.0) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail", exc.reason)
        except Exception:
            detail = exc.reason
        raise ValueError(f"server cancel failed ({exc.code}): {detail}") from exc
    except TimeoutError as exc:
        raise RuntimeError(
            "timed out contacting live BDF Studio server to cancel render job; retry when server responds"
        ) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise RuntimeError(
                "timed out contacting live BDF Studio server to cancel render job; retry when server responds"
            ) from exc
    except Exception:
        pass
    return dumps(service.cancel_offline_job(job_id).model_dump(mode="json"))


def export_project(project_id: str, fmt: str, output_path: str, start_ticks: int = -1, end_ticks: int = -1, include_lyrics: bool = True, include_phonemes: bool = True, merge_tracks: bool = False, track_ids: str = "") -> str:
    """Export a project; optional nonnegative tick range applies to audio masters/stems and MIDI/UFDATA score slices."""
    project = _store().get(project_id)
    if start_ticks < -1 or end_ticks < -1:
        raise ValueError("export range start_ticks and end_ticks must be nonnegative (or -1 to omit)")
    format_suffixes = {
        "abc": {".abc"},
        "mid": {".mid", ".midi"},
        "lrc": {".lrc"},
        "ustx": {".ustx"},
        "ufdata": {".ufdata"},
        "svp": {".svp"},
        "vpr": {".vpr"},
        "wav": {".wav"},
        "stems": {".zip"},
        "mp3": {".mp3"},
        "flac": {".flac"},
        "ogg": {".ogg"},
        "mp4": {".mp4"},
    }
    if fmt not in format_suffixes:
        raise ValueError(f"unsupported format: {fmt}")
    output = _validate_mcp_export_output_path(output_path, format_suffixes[fmt], f"export ({fmt})")
    start = None if start_ticks == -1 else start_ticks
    end = None if end_ticks == -1 else end_ticks
    if (start is None) != (end is None):
        raise ValueError("export range requires both start_ticks and end_ticks")
    selected_track_ids = [item.strip() for item in str(track_ids or "").split(",") if item.strip()] or None
    if selected_track_ids is not None and start is None:
        raise ValueError("track_ids requires start_ticks and end_ticks")
    if selected_track_ids is not None and fmt not in {"mid", "ufdata"}:
        raise ValueError("track_ids is currently supported only for MIDI/UFDATA score-range export")
    if selected_track_ids is not None:
        known_ids = {track.id for track in project.tracks}
        unknown = [track_id for track_id in selected_track_ids if track_id not in known_ids]
        if unknown:
            raise ValueError(f"unknown score export track ids: {', '.join(unknown)}")
    if start is not None:
        if end <= start:
            raise ValueError("export range must satisfy 0 <= start_ticks < end_ticks")
        if fmt not in {"wav", "mp3", "flac", "ogg", "stems", "mid", "ufdata"}:
            raise ValueError(f"range export is currently supported for audio masters/stems and MIDI/UFDATA score slices, not {fmt}")
    exporters = {"abc": lambda p, out: export_abc_file(p, out)[0], "mid": export_midi, "lrc": export_lrc, "ustx": export_ustx, "ufdata": export_ufdata, "svp": export_svp, "vpr": export_vpr, "wav": export_master_wav, "stems": export_stems_zip}
    if fmt in {"mp3", "flac", "ogg"}:
        export_compressed_master(project, output, fmt, start_ticks=start, end_ticks=end)
    elif fmt == "mp4":
        from bdf_studio.exporters.mv_video import export_mv_video

        export_mv_video(project, output)
    elif fmt == "wav":
        export_master_wav(project, output, start_ticks=start, end_ticks=end)
    elif fmt == "stems":
        export_stems_zip(project, output, start_ticks=start, end_ticks=end)
    elif fmt == "ufdata":
        export_ufdata(slice_project_score_range(project, start, end, track_ids=selected_track_ids) if start is not None else project, output, include_lyrics=include_lyrics, include_phonemes=include_phonemes, merge_tracks=merge_tracks)
    elif fmt == "mid":
        export_midi(slice_project_score_range(project, start, end, track_ids=selected_track_ids) if start is not None else project, output)
    else:
        exporters[fmt](project, output)
    mirror = mirror_export_to_handoff(project, output, fmt)
    payload = {"output": str(output), "bytes": output.stat().st_size}
    if mirror is not None:
        payload["handoff_mirror"] = mirror
    return dumps(payload)


def export_video(
    project_id: str,
    output_path: str,
    range_mode: str = "video",
    file_type: str = "mp4",
    video_codec: str = "h264",
    audio_codec: str = "aac",
    width: int = 0,
    height: int = 0,
    frame_rate: float = 0.0,
    video_bitrate: str = "8M",
    audio_bitrate: str = "320k",
    use_source_codecs: bool = False,
    start_ticks: int = -1,
    end_ticks: int = -1,
) -> str:
    """Export the project video with the project master mix using documented ACE Export Video controls."""
    project = _store().get(project_id)
    if start_ticks < -1 or end_ticks < -1:
        raise ValueError("export range start_ticks and end_ticks must be nonnegative (or -1 to omit)")
    settings = VideoExportSettings(
        file_type=file_type,
        video_codec=video_codec,
        audio_codec=audio_codec,
        width=width or None,
        height=height or None,
        frame_rate=frame_rate or None,
        video_bitrate=video_bitrate,
        audio_bitrate=audio_bitrate,
        use_source_codecs=use_source_codecs,
    )
    start = None if start_ticks == -1 else start_ticks
    end = None if end_ticks == -1 else end_ticks
    output = _validate_mcp_export_output_path(output_path, {f".{settings.file_type.lower()}"}, "video export")
    export_project_video(project, output, range_mode=range_mode, settings=settings, start_ticks=start, end_ticks=end)
    mirror = mirror_export_to_handoff(project, output, settings.file_type)
    payload = {"output": str(output), "bytes": output.stat().st_size, "range_mode": range_mode, "file_type": settings.file_type}
    if mirror is not None:
        payload["handoff_mirror"] = mirror
    return dumps(payload)


def save_and_notify(project) -> None:
    _store().save(project)
    notify_web(project)


def batch_add_notes(project_id: str, track_id: str, notes: list[dict]) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        added = editing.add_notes(project, track_id, notes)
        save_and_notify(project)
    return dumps([note.model_dump(mode="json") for note in added])


def update_note(project_id: str, track_id: str, note_id: str, patch: dict) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        note = editing.update_note(project, track_id, note_id, patch)
        save_and_notify(project)
    return dumps(note.model_dump(mode="json"))


def split_note(project_id: str, track_id: str, note_id: str, split_ticks: int) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        first, second = editing.split_note(project, track_id, note_id, split_ticks)
        save_and_notify(project)
    return dumps({"first": first.model_dump(mode="json"), "second": second.model_dump(mode="json")})


def insert_melisma(project_id: str, track_id: str, note_id: str, start_ticks: int, duration_ticks: int, pitch: int) -> str:
    """Insert a pitched melismatic continuation inside a host vocal note."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        melisma, notes = editing.insert_melismatic_note(project, track_id, note_id, start_ticks, duration_ticks, pitch)
        save_and_notify(project)
    return dumps({"melisma": melisma.model_dump(mode="json"), "notes": [note.model_dump(mode="json") for note in notes]})


def merge_notes(project_id: str, track_id: str, note_ids_json: str) -> str:
    """Merge exactly contiguous vocal notes, preserving pitch movement truthfully."""
    import json

    note_ids = json.loads(note_ids_json)
    if not isinstance(note_ids, list) or not all(isinstance(item, str) for item in note_ids):
        raise ValueError("note_ids_json must be a JSON array of note ids")
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        merged = editing.merge_notes(project, track_id, note_ids)
        save_and_notify(project)
    return dumps(merged.model_dump(mode="json"))


def ripple_delete_range(project_id: str, start_ticks: int, end_ticks: int) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = editing.ripple_delete_time_range(project, start_ticks, end_ticks)
        save_and_notify(project)
    return dumps(result)


def delete_note(project_id: str, track_id: str, note_id: str) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        deleted = editing.delete_note(project, track_id, note_id)
        if not deleted:
            raise KeyError(f"note not found: {note_id}")
        save_and_notify(project)
    return dumps({"deleted": True, "note_id": note_id})


def set_expression_lane(project_id: str, track_id: str, lane: str, points: list[dict]) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        parsed = editing.set_automation_lane(project, track_id, lane, points)
        save_and_notify(project)
    return dumps([point.model_dump(mode="json") for point in parsed])


def upsert_breath(project_id: str, track_id: str, breath: dict, breath_id: str | None = None) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        item = editing.upsert_breath(project, track_id, breath, breath_id)
        save_and_notify(project)
    return dumps(item.model_dump(mode="json"))


def delete_breath(project_id: str, track_id: str, breath_id: str) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        deleted = editing.delete_breath(project, track_id, breath_id)
        if not deleted:
            raise KeyError(f"breath not found: {breath_id}")
        save_and_notify(project)
    return dumps({"deleted": True, "breath_id": breath_id})


def set_clip_color_tool(project_id: str, clip_id: str, color: str = "") -> str:
    """Set an individual audio/MIDI clip color override; empty color restores track-following color."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        kind, clip = editing.set_clip_color(project, clip_id, color or None)
        save_and_notify(project)
    return dumps({"kind": kind, "clip": clip.model_dump(mode="json")})


def upsert_audio_clip(project_id: str, track_id: str, clip: dict, clip_id: str | None = None) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        item = editing.upsert_audio_clip(project, track_id, clip, clip_id)
        save_and_notify(project)
    return dumps(item.model_dump(mode="json"))


def _ensure_tracks_unfrozen(tracks: list[Any]) -> None:
    for track in tracks:
        if track.frozen is not None:
            raise FrozenTrackLockError(f"track '{track.name}' is frozen; unfreeze it before editing notes, clips, or effects")


def _cleanup_generated_audio_outputs(paths: list[Path | None], preserve_paths: set[str] | None = None) -> None:
    preserved = preserve_paths or set()
    for path in paths:
        if path is not None and str(path) not in preserved:
            Path(str(path)).unlink(missing_ok=True)


def consolidate_clips(project_id: str, track_id: str, clip_ids: list[str]) -> str:
    """Consolidate selected audio clips independently per owning audio/accompaniment track, baking trims/gain/fades/selected-clip crossfades/rendered warp output while preserving gaps; track_id is retained as a compatibility anchor."""
    store_obj = _store()
    uploads_dir = _uploads()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        project.track(track_id)
        selected_ids = set(clip_ids)
        affected_tracks = [track for track in project.tracks if any(clip.id in selected_ids for clip in track.clips)]
        _ensure_tracks_unfrozen(affected_tracks)
        results = consolidate_project_clips(project, clip_ids, uploads_dir)
        try:
            save_and_notify(project)
        except Exception:
            _cleanup_generated_audio_outputs([output for _result_track, _consolidated, output in results])
            raise
    rows = []
    for result_track, consolidated, output in results:
        media = core_media_entry(output)
        notify_media(media, "created")
        rows.append({"track": result_track.model_dump(mode="json"), "clip": consolidated.model_dump(mode="json"), "media": media})
    return dumps({"results": rows, "track": rows[0]["track"], "clip": rows[0]["clip"], "media": rows[0]["media"]})


def bounce_in_place(project_id: str, track_id: str, clip_id: str | None = None, destination: str = "replace") -> str:
    """Bounce a selected source clip or whole track into a standard editable PCM audio clip, either replacing in place or creating a new audio track."""
    store_obj = _store()
    uploads_dir = _uploads()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        project.track(track_id)
        source_track, destination_track, clip, output = bounce_track_in_place(
            project,
            track_id,
            uploads_dir,
            clip_id=clip_id,
            destination=destination,
        )
        save_and_notify(project)
    media = core_media_entry(output)
    notify_media(media, "created")
    return dumps({
        "source_track": source_track.model_dump(mode="json"),
        "track": destination_track.model_dump(mode="json"),
        "clip": clip.model_dump(mode="json"),
        "media": media,
    })


def freeze_track_tool(project_id: str, track_id: str) -> str:
    """Freeze a vocal, AI-instrument, or MIDI track into locked cached PCM while preserving its original editable source payload."""
    store_obj = _store()
    uploads_dir = _uploads()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        project.track(track_id)
        track, clip, output = freeze_track(project, track_id, uploads_dir)
        save_and_notify(project)
    media = core_media_entry(output)
    notify_media(media, "created")
    return dumps({"track": track.model_dump(mode="json"), "clip": clip.model_dump(mode="json"), "media": media})


def unfreeze_track_tool(project_id: str, track_id: str) -> str:
    """Unfreeze a frozen track, remove its cache representation, and restore normal source editing."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        project.track(track_id)
        track = unfreeze_track(project, track_id)
        save_and_notify(project)
    return dumps({"track": track.model_dump(mode="json")})


def process_clip(project_id: str, track_id: str, clip_id: str, operation: str, pitch_semitones: float = 0.0, formant_semitones: float = 0.0, tempo_factor: float | None = None) -> str:
    """Analyze, normalize, reverse, pitch-shift, time-stretch, or tempo-align the exact visible segment of an arrangement audio clip."""
    store_obj = _store()
    uploads_dir = _uploads()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = project.track(track_id)
        clip = next((item for item in track.clips if item.id == clip_id), None)
        if clip is None:
            raise KeyError(f"clip not found: {clip_id}")
        _ensure_tracks_unfrozen([track])
        original_path = str(clip.path)
        updated, output, analyzed_bpm = process_audio_clip(
            project,
            clip,
            operation,
            uploads_dir,
            pitch_semitones=pitch_semitones,
            formant_semitones=formant_semitones,
            tempo_factor=tempo_factor,
        )
        try:
            save_and_notify(project)
        except Exception:
            _cleanup_generated_audio_outputs([output], preserve_paths={original_path})
            raise
    media = None
    if output is not None:
        media = core_media_entry(output)
        notify_media(media, "created")
    return dumps({"clip": updated.model_dump(mode="json"), "media": media, "analyzed_bpm": analyzed_bpm})


def warp_clip(project_id: str, track_id: str, clip_id: str, enabled: bool | None = None, markers: list[dict] | None = None, reset: bool = False, sync_project: bool = False, mode: str | None = None, set_clip_start: float | None = None, slide: float | None = None) -> str:
    """Edit non-destructive warp markers, toggle warp, or reset markers; playback/export use the truthfully rendered proxy, the end marker may change output duration, and set_clip_start rebases the unwarped crop while preserving out-of-range markers; slide translates the whole unwarped source inside fixed clip bounds without stretching."""
    store_obj = _store()
    uploads_dir = _uploads()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = project.track(track_id)
        clip = next((item for item in track.clips if item.id == clip_id), None)
        if clip is None:
            raise KeyError(f"clip not found: {clip_id}")
        _ensure_tracks_unfrozen([track])
        original_path = str(clip.path)
        output = None
        if reset:
            updated, output = reset_clip_warp_markers(project, clip, uploads_dir)
        elif sync_project:
            updated, output = sync_clip_warp_to_project(project, clip, uploads_dir)
        elif mode is not None:
            updated, output = set_clip_warp_mode(project, clip, mode, uploads_dir)
        elif set_clip_start is not None:
            updated, output = set_clip_start_at_warp_position(project, clip, set_clip_start, uploads_dir)
        elif slide is not None:
            updated, output = slide_clip_warp(project, clip, slide, uploads_dir)
        elif markers is not None:
            updated, output = update_clip_warp_markers(project, clip, coerce_warp_marker_payloads(markers), uploads_dir)
        elif enabled is not None:
            updated, output = set_clip_warp_enabled(project, clip, enabled, uploads_dir)
        else:
            raise ValueError("provide enabled, markers, mode, set_clip_start, slide, reset, or sync_project")
        try:
            save_and_notify(project)
        except Exception:
            _cleanup_generated_audio_outputs([output], preserve_paths={original_path})
            raise
    media = None
    if output is not None:
        media = core_media_entry(output)
        notify_media(media, "created")
    return dumps({"clip": updated.model_dump(mode="json"), "media": media})


def set_clip_bpm(project_id: str, track_id: str, clip_id: str, bpm: float | None = None, clear: bool = False) -> str:
    """Manually set or clear a clip's reference-only analyzed BPM without affecting playback or warping."""
    if clear and bpm is not None:
        raise ValueError("choose either bpm or clear")
    if not clear and bpm is None:
        raise ValueError("provide bpm or clear")
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        source_track = project.track(track_id)
        clip = next((item for item in source_track.clips if item.id == clip_id), None)
        if clip is None:
            raise KeyError(f"clip not found: {clip_id}")
        set_clip_analyzed_bpm(clip, None if clear else bpm)
        save_and_notify(project)
    return dumps({"clip": clip.model_dump(mode="json")})


async def clip_vocal_to_midi(project_id: str, track_id: str, clip_id: str) -> str:
    """Convert the exact visible segment of an arrangement audio clip into aligned editable vocal notes with best-effort real lyric alignment."""
    store_obj = _store()
    snapshot = await asyncio.to_thread(store_obj.get, project_id)
    source_track = snapshot.track(track_id)
    clip = next((item for item in source_track.clips if item.id == clip_id), None)
    if clip is None:
        raise KeyError(f"clip not found: {clip_id}")
    analysis_project = snapshot.model_copy(deep=True)
    clip_copy = clip.model_copy(deep=True)
    track, provenance = await asyncio.to_thread(vocal_midi_track_from_clip, analysis_project, clip_copy)

    def _commit_vocal_to_midi():
        with _project_mutation_lock(project_id):
            fresh = store_obj.get(project_id)
            fresh_track = fresh.track(track_id)
            if next((item for item in fresh_track.clips if item.id == clip_id), None) is None:
                raise KeyError(f"clip not found: {clip_id}")
            if track.id not in {item.id for item in fresh.tracks}:
                fresh.add_track(track.model_copy(deep=True))
            editing.validate_project(fresh)
            conversions = list(fresh.metadata.get("vocal_midi_conversions", []))
            conversions.append(dict(provenance))
            fresh.metadata["vocal_midi_conversions"] = conversions
            save_and_notify(fresh)

    await asyncio.to_thread(_commit_vocal_to_midi)
    return dumps({"track": track.model_dump(mode="json"), "provenance": provenance})


def delete_clip_time_range_tool(project_id: str, start_ticks: int, end_ticks: int) -> str:
    """Delete a half-open arrangement time range from intersecting audio and MIDI clips."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = delete_clip_time_range_operation(project, start_ticks, end_ticks)
        save_and_notify(project)
    return dumps(result)


def set_clip_time_range_disabled_tool(project_id: str, start_ticks: int, end_ticks: int, disabled: bool = True) -> str:
    """Split out a half-open arrangement range and activate/deactivate only the covered audio/MIDI pieces."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = set_clip_time_range_disabled_operation(project, start_ticks, end_ticks, disabled)
        save_and_notify(project)
    return dumps(result)


def move_clip_time_range_tool(project_id: str, start_ticks: int, end_ticks: int, delta_ticks: int) -> str:
    """Split out a half-open arrangement range and move the covered audio/MIDI portions horizontally as one group."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = move_clip_time_range_operation(project, start_ticks, end_ticks, delta_ticks)
        save_and_notify(project)
    return dumps(result)


def move_arrangement_range_tool(project_id: str, media_track_ids: str, vocal_track_ids: str, start_ticks: int, end_ticks: int, delta_ticks: int, track_delta: int = 0) -> str:
    """Atomically move one half-open arrangement range horizontally and across compatible audio/MIDI/vocal lanes, validating on a copy before mutating the project."""
    media_ids = [item.strip() for item in media_track_ids.split(",") if item.strip()]
    vocal_ids = [item.strip() for item in vocal_track_ids.split(",") if item.strip()]
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = move_arrangement_time_range(project, media_ids, vocal_ids, start_ticks, end_ticks, delta_ticks, track_delta)
        save_and_notify(project)
    return dumps(result)


def duplicate_arrangement_range_tool(project_id: str, media_track_ids: str, vocal_track_ids: str, start_ticks: int, end_ticks: int) -> str:
    """Atomically duplicate one half-open arrangement range across selected non-vocal clip lanes and vocal note lanes, validating on a copy before mutating the project."""
    media_ids = [item.strip() for item in media_track_ids.split(",") if item.strip()]
    vocal_ids = [item.strip() for item in vocal_track_ids.split(",") if item.strip()]
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = duplicate_arrangement_time_range(project, media_ids, vocal_ids, start_ticks, end_ticks)
        save_and_notify(project)
    return dumps(result)


def paste_arrangement_range_tool(project_id: str, clipboard_json: str, cursor_ticks: int) -> str:
    """Atomically paste serialized copied audio/MIDI/vocal arrangement content at one cursor, preserving range-relative positions and validating on a copy before mutating the project."""
    payload = json.loads(clipboard_json)
    if not isinstance(payload, dict):
        raise ValueError("arrangement paste clipboard JSON must be an object")
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = paste_arrangement_time_range(
            project,
            payload.get("audio_items") or [],
            payload.get("midi_items") or [],
            payload.get("vocal_items") or [],
            cursor_ticks,
        )
        save_and_notify(project)
    return dumps(result)


def split_clip_time_range_tool(project_id: str, start_ticks: int, end_ticks: int) -> str:
    """Split out the covered part of intersecting audio and MIDI clips into contiguous pieces."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = split_clip_time_range_operation(project, start_ticks, end_ticks)
        save_and_notify(project)
    return dumps(result)


def vocal_range(project_id: str, track_id: str, operation: str, start_ticks: int, end_ticks: int, delta_ticks: int = 0) -> str:
    """Copy, split, delete, or move vocal notes in a half-open arrangement range using truthful phoneme/pitch/vibrato boundary semantics."""
    store_obj = _store()
    if operation == "copy":
        project = store_obj.get(project_id)
        notes = copy_vocal_note_range(project, track_id, start_ticks, end_ticks, zero_based=True)
        return dumps({"notes": [note.model_dump(mode="json") for note in notes], "count": len(notes)})
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        if operation == "split":
            result = split_vocal_note_range(project, track_id, start_ticks, end_ticks)
        elif operation == "delete":
            result = delete_vocal_note_range(project, track_id, start_ticks, end_ticks)
        elif operation == "move":
            result = move_vocal_note_range(project, track_id, start_ticks, end_ticks, delta_ticks)
        else:
            raise ValueError("operation must be copy, split, delete, or move")
        save_and_notify(project)
    return dumps(result)


def set_vocal_clip_disabled_tool(project_id: str, track_id: str, clip_id: str, disabled: bool) -> str:
    """Activate/deactivate one durable vocal clip without deleting notes; disabled clips are excluded from vocal render input."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = set_vocal_clip_disabled(project, track_id, clip_id, disabled)
        save_and_notify(project)
    return dumps(result)


def resize_vocal_clip_tool(project_id: str, track_id: str, clip_id: str, start_ticks: int, end_ticks: int) -> str:
    """Resize one durable vocal clip, explicitly destructively trimming member notes at shrunken edges and rejecting durable-shell overlap."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = resize_vocal_clip(project, track_id, clip_id, start_ticks, end_ticks)
        save_and_notify(project)
    return dumps(result)


def split_vocal_clip_tool(project_id: str, track_id: str, clip_id: str, split_ticks: int) -> str:
    """Split one durable vocal clip and any note crossing the position using truthful lyric/phoneme continuation and shell-only clip splitting."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = split_vocal_clip_at(project, track_id, clip_id, split_ticks)
        save_and_notify(project)
    return dumps(result)


def copy_vocal_clip_tool(project_id: str, track_id: str, clip_id: str) -> str:
    """Copy one durable vocal clip as a zero-based JSON clipboard payload including notes, clip-owned Vocal Control, in-shell legacy performance points, and breaths."""
    project = _store().get(project_id)
    return dumps(copy_vocal_clip(project, track_id, clip_id))


def paste_vocal_clip_tool(project_id: str, track_id: str, clipboard: dict, start_ticks: int) -> str:
    """Atomically paste a copied durable vocal clip at an explicit arrangement tick, rejecting shell/note overlap before mutation."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = paste_vocal_clip(project, track_id, clipboard, start_ticks)
        save_and_notify(project)
    return dumps(result)


def duplicate_vocal_clip_tool(project_id: str, track_id: str, clip_id: str, start_ticks: int | None = None) -> str:
    """Duplicate one durable vocal clip at an explicit position or immediately after its shell."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = duplicate_vocal_clip(project, track_id, clip_id, start_ticks)
        save_and_notify(project)
    return dumps(result)


def delete_vocal_clip_tool(project_id: str, track_id: str, clip_id: str) -> str:
    """Delete one durable vocal clip plus member notes, in-shell breaths, and in-shell legacy performance automation."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = delete_vocal_clip(project, track_id, clip_id)
        save_and_notify(project)
    return dumps(result)


def move_vocal_ranges_tool(project_id: str, track_ids: str, start_ticks: int, end_ticks: int, delta_ticks: int, track_delta: int = 0) -> str:
    """Atomically move the same half-open vocal arrangement range horizontally and across vocal lanes on multiple vocal tracks, validating every track before mutating any."""
    ids = [item.strip() for item in track_ids.split(",") if item.strip()]
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = move_vocal_note_ranges(project, ids, start_ticks, end_ticks, delta_ticks, track_delta)
        save_and_notify(project)
    return json.dumps(result)


def paste_vocal_notes_tool(project_id: str, track_id: str, notes_json: str, start_ticks: int) -> str:
    """Paste serialized relative/zero-based vocal notes into a vocal track, rejecting overlaps rather than destroying lyrics."""
    notes = coerce_vocal_paste_notes(json.loads(notes_json))
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        pasted = paste_vocal_notes(project, track_id, notes, start_ticks)
        save_and_notify(project)
    return dumps({"notes": [note.model_dump(mode="json") for note in pasted], "count": len(pasted)})


def paste_vocal_note_ranges_tool(project_id: str, operations_json: str) -> str:
    """Atomically paste serialized relative/zero-based vocal notes into multiple vocal tracks, validating every lane before mutating any."""
    operations = json.loads(operations_json)
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = paste_vocal_note_ranges(project, operations)
        save_and_notify(project)
    return dumps(result)


def delete_audio_clip(project_id: str, track_id: str, clip_id: str) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        deleted = editing.delete_audio_clip(project, track_id, clip_id)
        if not deleted:
            raise KeyError(f"clip not found: {clip_id}")
        save_and_notify(project)
    return dumps({"deleted": True, "clip_id": clip_id})


def set_master_volume(project_id: str, volume: float) -> str:
    """Set the project master output fader gain (0–2 linear, 1=0dB); playback and master export scale truthfully after the unity-loudness baseline."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        value = set_project_master_volume(project, volume)
        save_and_notify(project)
    return dumps({"master_volume": value})


def set_room_size(project_id: str, room_size: str) -> str:
    """Set the shared ACE-style Room Effect size: studio_8 (8m), choir_16 (16m), or church_30 (30m)."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        value = set_project_room_size(project, room_size)
        save_and_notify(project)
    return dumps({"room_size": value})


def set_tempo_map(project_id: str, bpm: float | None = None, points: list[dict] | None = None) -> str:
    if bpm is None and points is None:
        raise ValueError("set_tempo_map requires at least bpm or points")
    store_obj = _store()
    uploads_dir = _uploads()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        before = project.model_copy(deep=True)
        effective_points = [pt.model_dump(mode="json") for pt in project.tempo_map] if points is None else points
        tempo_map = editing.set_tempo_map(project, bpm, effective_points)
        retarget_warp_markers_for_tempo_change(before, project, uploads_dir)
        save_and_notify(project)
    return dumps({"bpm": project.bpm, "tempo_map": [point.model_dump(mode="json") for point in tempo_map]})


def set_signature_map(project_id: str, numerator: int | None = None, denominator: int | None = None, points: list[dict] | None = None) -> str:
    """Set the initial time signature and positive-bar measure-addressed section signature markers."""
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        initial = None
        if numerator is not None or denominator is not None:
            initial = project.time_signature.model_dump()
            if numerator is not None:
                initial["numerator"] = numerator
            if denominator is not None:
                initial["denominator"] = denominator
        effective_points = [pt.model_dump(mode="json") for pt in project.signature_map] if points is None else points
        signature_map = editing.set_signature_map(project, initial, effective_points)
        save_and_notify(project)
    return dumps({
        "time_signature": project.time_signature.model_dump(mode="json"),
        "signature_map": [point.model_dump(mode="json") for point in signature_map],
    })


def voice_library() -> VoiceLibrary:
    return VoiceLibrary(_data_dir() / "voices")


def instrument_library() -> InstrumentLibrary:
    return InstrumentLibrary(_data_dir() / "instruments")


def list_voices() -> str:
    """List persistent zero-shot reference voices with truthful measured quality metadata."""
    return dumps([voice.model_dump(mode="json") for voice in voice_library().list()])


def list_voice_library() -> str:
    """List voices plus local-only likes/recent state; no ACE cloud or proprietary singer catalog is implied."""
    return dumps(voice_library().library_payload())


def like_voice(voice_id: str, liked: bool = True) -> str:
    """Persistently like or unlike an existing custom/premade voice in the local library."""
    voice_library().set_voice_like(voice_id, liked)
    return dumps(voice_library().library_payload())


def record_voice_use(voice_id: str) -> str:
    """Record a real local voice assignment/placement use for Recent ordering."""
    voice_library().record_voice_use(voice_id)
    return dumps(voice_library().library_payload())


def import_voice(path: str, name: str = "") -> str:
    """Import a local reference audio file into the persistent voice library."""
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"reference voice not found: {source}")
    library = voice_library()
    with source.open("rb") as stream:
        voice = library.create(source.name, stream)
    if name.strip():
        voice = library.rename(voice.id, name)
    notify_voice_library({"action": "created", "voice": voice.model_dump(mode="json")})
    return dumps(voice.model_dump(mode="json"))


def trim_voice(voice_id: str, start_seconds: float, end_seconds: float) -> str:
    """Create an exact sample-based trimmed copy of a reference voice."""
    voice = voice_library().create_trimmed_copy(voice_id, start_seconds, end_seconds)
    notify_voice_library({"action": "created", "voice": voice.model_dump(mode="json")})
    return dumps(voice.model_dump(mode="json"))


def rename_voice(voice_id: str, name: str) -> str:
    """Rename a persistent zero-shot reference voice."""
    voice = voice_library().rename(voice_id, name)
    notify_voice_library({"action": "renamed", "voice": voice.model_dump(mode="json")})
    return dumps(voice.model_dump(mode="json"))


def delete_voice(voice_id: str, unassign: bool = False) -> str:
    """Delete a reference voice; active project use requires explicit unassign=true."""
    def _publish_under_lock(proj) -> None:
        with _project_mutation_lock(proj.id):
            notify_web(proj)

    try:
        result = delete_voice_with_project_cleanup(_store(), voice_library(), voice_id, unassign=unassign, publish_project=_publish_under_lock)
    except RuntimeError as exc:
        raise ValueError(str(exc) + "; pass unassign=true to remove the assignment explicitly") from exc
    notify_voice_library({"action": "deleted", "voice_id": voice_id, "unassigned": result["unassigned"]})
    return dumps({"ok": True, **result})


def list_unison_presets() -> str:
    """List local Voice Library vocal-Unison presets; no cloud synchronization is implied."""
    return dumps([preset.model_dump(mode="json") for preset in voice_library().list_unison_presets()])


def save_unison_preset(project_id: str, track_id: str, name: str, tags: list[str] | None = None, language: str = "") -> str:
    """Save the track's current vocal Unison layer configuration as a local preset."""
    project = _store().get(project_id)
    snapshot = unison_preset_snapshot(project, track_id)
    preset = voice_library().save_unison_preset(name, tags or [], language or project.track(track_id).language, snapshot["offset_ms"], snapshot["spread"], snapshot["voices"])
    notify_voice_library({"action": "unison_preset_saved", "preset": preset.model_dump(mode="json")})
    return dumps(preset.model_dump(mode="json"))


def apply_unison_preset_to_track(project_id: str, track_id: str, preset_id: str) -> str:
    """Apply a local vocal-Unison preset as fresh editable rows on a vocal track."""
    vlib = voice_library()
    preset = vlib.get_unison_preset(preset_id)
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = apply_unison_preset(project, track_id, preset, voice_library=vlib)
        save_and_notify(project)
    return dumps({"track": track.model_dump(mode="json"), "preset": preset.model_dump(mode="json")})


def update_unison_preset(preset_id: str, name: str | None = None, tags: list[str] | None = None, language: str | None = None) -> str:
    """Rename or edit local preset tags/language metadata."""
    preset = voice_library().update_unison_preset(preset_id, name, tags, language)
    notify_voice_library({"action": "unison_preset_updated", "preset": preset.model_dump(mode="json")})
    return dumps(preset.model_dump(mode="json"))


def delete_unison_preset(preset_id: str) -> str:
    """Delete a local vocal-Unison preset without affecting tracks already using it."""
    preset = voice_library().delete_unison_preset(preset_id)
    notify_voice_library({"action": "unison_preset_deleted", "preset_id": preset_id})
    return dumps({"ok": True, "deleted": preset.model_dump(mode="json")})


def assign_voice(project_id: str, track_id: str, voice_id: str, reference_voice_path: str | None = None) -> str:
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = editing.assign_voice(project, track_id, voice_id, reference_voice_path)
        save_and_notify(project)
    return dumps(result)


async def import_audio_project(path: str, title: str | None = None) -> str:
    source = Path(path)
    if not source.exists():
        raise ValueError(f"audio file does not exist: {source}")
    project = await asyncio.to_thread(project_from_audio, source, title)
    await asyncio.to_thread(_store().save, project)
    await _notify_web_async(project)
    return dumps(project.model_dump(mode="json"))


def import_midi_project(path: str, title: str | None = None) -> str:
    project = import_midi(Path(path), title=title)
    _store().save(project)
    notify_web(project)
    return dumps(project.model_dump(mode="json"))


def import_musicxml_project(path: str, title: str | None = None, mode: str = "auto", lyric_verse: str = "") -> str:
    """Import partwise/timewise MusicXML/.mxl as vocal lyric parts plus General MIDI instrumental parts, optionally selecting one lyric verse while preserving all verses."""
    project = import_musicxml(Path(path), title=title, mode=mode, lyric_verse=lyric_verse or None)
    _store().save(project)
    notify_web(project)
    return dumps(project.model_dump(mode="json"))


def import_vocal_ufdata_into_project(project_id: str, path: str, track_id: str = "", start_ticks: int = 0) -> str:
    """Import a UtaFormatix .ufdata file into an existing project at an arrangement position.

    Notes, lyrics, explicitly retimed phonemes, and representable stepped pitch automation
    are placed into durable vocal clips. File tick zero maps to start_ticks and destination
    tempo remains authoritative. Multi-file placement and non-vocal conversion are outside
    this vocal-format slice.
    """
    imported = import_ufdata(Path(path), title=Path(path).stem)
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = place_imported_vocal_midi_project(project, imported, track_id or None, start_ticks, source_format="Ufdata")
        save_and_notify(project)
    return dumps({
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "track_results": result["track_results"],
        "vocal_tracks_imported": result["vocal_tracks_imported"],
        "vocal_notes_imported": result["vocal_notes_imported"],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    })


def import_score_files_into_project(project_id: str, paths: list[str], start_ticks: int = 0, split_polyphony: bool = False) -> str:
    """Atomically import multiple score files onto empty arrangement canvas in order.

    Paths may mix .mid/.midi/.musicxml/.xml/.mxl/.ufdata. Each file's content is placed
    as an independent group with file tick zero at start_ticks, using existing truthful
    MIDI/Ufdata vocal placement and unified MusicXML vocal/instrumental placement. This
    bounded multi-file slice requires empty canvas because ACE does not document exact
    lane reuse/insertion semantics for multi-file drops onto occupied lanes. The whole
    batch succeeds or fails atomically; destination tempo remains authoritative.
    """
    items = []
    for raw in paths:
        path = Path(raw)
        suffix = path.suffix.lower()
        if suffix in {".mid", ".midi"}:
            items.append(("midi", import_midi(path, title=path.stem, split_polyphony=split_polyphony)))
        elif suffix in {".musicxml", ".xml", ".mxl"}:
            items.append(("musicxml", import_musicxml(path, title=path.stem)))
        elif suffix == ".ufdata":
            items.append(("ufdata", import_ufdata(path, title=path.stem)))
        else:
            raise ValueError("score file batch supports only .mid/.midi/.musicxml/.xml/.mxl/.ufdata files")
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        result = place_imported_score_file_batch(project, items, None, start_ticks)
        save_and_notify(project)
    return dumps({
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "file_results": result["file_results"],
        "files_imported": result["files_imported"],
        "vocal_tracks_imported": result["vocal_tracks_imported"],
        "vocal_notes_imported": result["vocal_notes_imported"],
        "instrumental_parts_imported": result["instrumental_parts_imported"],
        "instrumental_tracks_imported": result["instrumental_tracks_imported"],
        "instrumental_clips_imported": result["instrumental_clips_imported"],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    })


def import_ufdata_project(path: str, title: str | None = None) -> str:
    """Import a UtaFormatix .ufdata vocal project with notes, phonemes, tempo/signature maps, and stepped pitch where representable."""
    project = import_ufdata(Path(path), title=title)
    _store().save(project)
    notify_web(project)
    return dumps(project.model_dump(mode="json"))


def list_instrument_unison_presets() -> str:
    """List local user-saved AI-instrument Unison presets; no ACE cloud/premade preset parity is claimed."""
    return dumps([preset.model_dump(mode="json") for preset in instrument_library().list_presets()])


def save_instrument_unison_preset(project_id: str, track_id: str, name: str, tags: list[str] | None = None) -> str:
    """Save an enabled AI-instrument Unison configuration as a local preset."""
    project = _store().get(project_id)
    snapshot = instrument_unison_preset_snapshot(project, track_id)
    preset = instrument_library().save_preset(name, tags or [], snapshot["offset_ms"], snapshot["spread"], snapshot["layers"])
    notify_instrument_library({"action": "instrument_unison_preset_saved", "preset": preset.model_dump(mode="json")})
    return dumps(preset.model_dump(mode="json"))


def apply_instrument_unison_preset_to_track(project_id: str, track_id: str, preset_id: str) -> str:
    """Apply a local AI-instrument Unison preset to an AI instrument track."""
    preset = instrument_library().get_preset(preset_id)
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = apply_instrument_unison_preset(project, track_id, preset)
        save_and_notify(project)
    return dumps({"track": track.model_dump(mode="json"), "preset": preset.model_dump(mode="json")})


def update_instrument_unison_preset(preset_id: str, name: str | None = None, tags: list[str] | None = None) -> str:
    """Rename or retag a local AI-instrument Unison preset."""
    preset = instrument_library().update_preset(preset_id, name, tags)
    notify_instrument_library({"action": "instrument_unison_preset_updated", "preset": preset.model_dump(mode="json")})
    return dumps(preset.model_dump(mode="json"))


def delete_instrument_unison_preset(preset_id: str) -> str:
    """Delete a local AI-instrument Unison preset without altering tracks."""
    preset = instrument_library().delete_preset(preset_id)
    notify_instrument_library({"action": "instrument_unison_preset_deleted", "preset_id": preset_id})
    return dumps({"ok": True, "deleted": preset.model_dump(mode="json")})


def system_diagnostics() -> str:
    """Return host GPU, memory/pagefile, FFmpeg filter, and open model readiness diagnostics."""
    return dumps(collect_runtime_diagnostics(data_dir=_data_dir()))


def notify_handoff_settings() -> None:
    try:
        import urllib.request

        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/handoff-settings-updated", data=b"{}", headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
    except Exception:
        pass


def handoff_status() -> str:
    return json.dumps(_handoff_service().status(), ensure_ascii=False)


def configure_handoff(directory: str | None = None, enabled: bool | None = None, watch_enabled: bool | None = None, auto_mirror_renders: bool | None = None, auto_mirror_exports: bool | None = None) -> str:
    patch = {}
    if directory is not None:
        patch["directory"] = directory
    if enabled is not None:
        patch["enabled"] = enabled
    if watch_enabled is not None:
        patch["watch_enabled"] = watch_enabled
    if auto_mirror_renders is not None:
        patch["auto_mirror_renders"] = auto_mirror_renders
    if auto_mirror_exports is not None:
        patch["auto_mirror_exports"] = auto_mirror_exports
    handoff = _handoff_service()
    settings = handoff.update_settings(patch)
    notify_handoff_settings()
    return json.dumps({"ok": True, "settings": settings, "status": handoff.status()}, ensure_ascii=False)


def scan_handoff_hotfolder() -> str:
    handoff = _handoff_service()
    return json.dumps({"ok": True, "detected": handoff.scan_once(strict=True), "status": handoff.status()}, ensure_ascii=False)


def _handoff_root() -> Path:
    root = _handoff_service().configured_directory()
    if root is None:
        raise ValueError("configure and enable a handoff directory first")
    return root


def export_handoff_package_tool(project_id: str) -> str:
    return json.dumps(export_handoff_package(_store().get(project_id), _handoff_root()), ensure_ascii=False)


def prepare_handoff_stems(project_id: str) -> str:
    return json.dumps(prepare_stems_handoff(_store().get(project_id), _handoff_root()), ensure_ascii=False)


def prepare_handoff_rendered_vocal(project_id: str, track_id: str) -> str:
    return json.dumps(prepare_rendered_vocal_track(_store().get(project_id), track_id, _handoff_root()), ensure_ascii=False)


def prepare_handoff_clip(project_id: str, track_id: str, kind: str, clip_id: str) -> str:
    if kind not in {"audio", "midi", "vocal", "video"}:
        raise ValueError("handoff clip kind must be audio, midi, vocal, or video")
    return json.dumps(prepare_clip_handoff(_store().get(project_id), track_id, kind, clip_id, _handoff_root()), ensure_ascii=False)


def export_project_abc(project_id: str, output_path: str = "", track_id: str = "", include_chords: bool = True, include_ins: bool = False) -> str:
    """Export an BDF Studio project's vocal/chord score as ABC notation (optionally writing to output_path)."""
    project = _store().get(project_id)
    if output_path.strip():
        safe_out = _validate_mcp_export_output_path(output_path, {".abc"}, "ABC export")
        out, payload = export_abc_file(project, safe_out, track_id=track_id or None, include_chords=include_chords, include_ins=include_ins)
        mirror = mirror_export_to_handoff(project, out, "abc")
        result = {"output": str(out), "bytes": out.stat().st_size, **payload}
        if mirror is not None:
            result["handoff_mirror"] = mirror
        return dumps(result)
    return dumps(project_to_abc(project, track_id=track_id or None, include_chords=include_chords, include_ins=include_ins))


def flash_status() -> str:
    """Inspect local ACE Music v1 Flash HTTP service readiness and metadata."""
    return dumps(_flash_client().status(force=True))


def list_diffsinger_voicebanks() -> str:
    """List installed OpenUtau DiffSinger ONNX voicebanks, vocoders, and warm session status."""
    service = _render_service()
    return dumps({
        "voicebanks": [vb.to_dict() for vb in service.diffsinger_library.list_voicebanks()],
        "vocoders": [voc.to_dict() for voc in service.diffsinger_library.list_vocoders()],
        "status": service.diffsinger_engine.status(),
    })


def import_diffsinger_voicebank(path: str, kind: str = "auto") -> str:
    """Safely import a local OpenUtau DiffSinger voicebank/vocoder folder or .zip/.ouvb/.oudep archive."""
    if kind not in {"auto", "voicebank", "vocoder"}:
        raise ValueError("kind must be auto, voicebank, or vocoder")
    return dumps(_render_service().diffsinger_library.import_path(path, kind_hint=kind))


def set_track_vocal_engine(
    project_id: str,
    track_id: str,
    vocal_engine: str = "auto",
    diffsinger_voicebank_id: str = "",
    diffsinger_vocoder_id: str = "",
    diffsinger_language: str = "",
    diffsinger_steps: int | None = None,
    diffsinger_depth: float | None = None,
    diffsinger_quality: str | None = None,
) -> str:
    """Configure a vocal track's synthesis engine routing (auto/soulx/diffsinger) and DiffSinger parameters."""
    patch: dict[str, Any] = {
        "vocal_engine": vocal_engine,
        "diffsinger_voicebank_id": diffsinger_voicebank_id,
        "diffsinger_vocoder_id": diffsinger_vocoder_id,
        "diffsinger_language": diffsinger_language,
    }
    if diffsinger_quality is not None:
        patch["diffsinger_quality"] = diffsinger_quality
    if diffsinger_steps is not None:
        patch["diffsinger_steps"] = diffsinger_steps
    if diffsinger_depth is not None:
        patch["diffsinger_depth"] = diffsinger_depth
    store_obj = _store()
    with _project_mutation_lock(project_id):
        project = store_obj.get(project_id)
        track = editing.update_track(project, track_id, patch)
        save_and_notify(project)
    return dumps(track.model_dump(mode="json"))


async def predict_diffsinger_pitch(
    project_id: str,
    track_id: str,
    voicebank_id: str = "",
    steps: int = 12,
    start_ticks: int | None = None,
    end_ticks: int | None = None,
) -> str:
    """Run DiffSinger linguistic + duration + pitch ONNX predictors for an AI pitch preview curve."""
    result = await asyncio.to_thread(
        _render_service().predict_vocal_ai_pitch,
        project_id,
        track_id,
        voicebank_id=voicebank_id,
        steps=steps,
        start_ticks=start_ticks,
        end_ticks=end_ticks,
    )
    return dumps(result)


async def bake_diffsinger_pitch(
    project_id: str,
    track_id: str,
    voicebank_id: str = "",
    steps: int = 12,
    start_ticks: int | None = None,
    end_ticks: int | None = None,
    recalculate: bool = False,
) -> str:
    """Bake DiffSinger AI pitch prediction into editable pitch_cents points for fine tuning."""
    result = await asyncio.to_thread(
        _render_service().bake_predicted_pitch,
        project_id,
        track_id,
        voicebank_id=voicebank_id,
        steps=steps,
        start_ticks=start_ticks,
        end_ticks=end_ticks,
        recalculate=recalculate,
    )
    await _notify_project_id_async(project_id)
    return dumps({k: v for k, v in result.items() if k != "project"})


def list_diffsinger_catalog() -> str:
    """List curated downloadable open-source DiffSinger voicebanks and nsf_hifigan vocoders."""
    return dumps({"items": _render_service().catalog_installer.list_diffsinger_catalog()})


async def install_diffsinger_catalog_item(item_id: str, use_mirror: bool = False) -> str:
    """Download, verify SHA-256, and install an open-source DiffSinger catalog voicebank or vocoder."""
    result = await asyncio.to_thread(_render_service().catalog_installer.install_item, item_id, use_mirror=use_mirror)
    return dumps(result)


def list_soundfont_catalog() -> str:
    """List FluidSynth GM status and curated lightweight open SoundFont (.sf2) packages."""
    from bdf_studio.engines.fluidsynth import fluidsynth_status

    return dumps({
        "fluidsynth": fluidsynth_status(),
        "catalog": _render_service().catalog_installer.list_soundfont_catalog(),
    })


async def install_soundfont_catalog_item(item_id: str) -> str:
    """Download, verify RIFF/sfbk header, and install a curated open GM SoundFont (.sf2)."""
    from bdf_studio.engines.fluidsynth import fluidsynth_status

    result = await asyncio.to_thread(_render_service().catalog_installer.install_item, item_id)
    await asyncio.to_thread(notify_soundfont_library, {"action": "installed", "item_id": item_id})
    return dumps({**result, "fluidsynth": fluidsynth_status()})


def set_diffsinger_voice_mix(
    project_id: str,
    track_id: str,
    speaker_mix: dict[str, float],
) -> str:
    """Configure weighted spk_embed VoiceMix weights on a multi-speaker DiffSinger vocal track."""
    with _project_mutation_lock(project_id):
        track = _render_service().set_diffsinger_voice_mix(project_id, track_id, speaker_mix)
        notify_web(_store().get(project_id))
    return dumps(track.model_dump(mode="json"))


async def apply_diffsinger_predicted_phonemes(
    project_id: str,
    track_id: str,
    voicebank_id: str = "",
    steps: int = 12,
    overwrite_locked: bool = False,
) -> str:
    """Populate note phonemes from DiffSinger dur.onnx predictions for visual boundary editing."""
    result = await asyncio.to_thread(
        _render_service().apply_predicted_phonemes,
        project_id,
        track_id,
        voicebank_id=voicebank_id,
        steps=steps,
        overwrite_locked=overwrite_locked,
    )
    await _notify_project_id_async(project_id)
    return dumps(result)


def import_svp_project(path: str, title: str | None = None) -> str:
    """Import a Synthesizer V Studio .svp project with notes, phonemes, vibrato, and expression curves."""
    project = import_svp(Path(path), title=title)
    _store().save(project)
    notify_web(project)
    return dumps(project.model_dump(mode="json"))


def _import_flash_session_locked(
    flash,
    store_obj: ProjectStore,
    service: RenderService,
    project_id: str,
    session_id: str,
    uploads_dir: Path,
    *,
    track_name: str = "",
    start_ticks: int = 0,
    split_stems: bool = False,
    extract_vocal_midi: bool = False,
):
    with shared_project_mutation_lock(store_obj, project_id):
        imported = import_flash_session_to_project(
            flash,
            store_obj,
            service,
            project_id,
            session_id,
            uploads_dir,
            track_name=track_name,
            start_ticks=start_ticks,
            split_stems=split_stems,
            extract_vocal_midi=extract_vocal_midi,
        )
        notify_web(imported["project"])
        return imported


async def flash_generate_from_score(
    project_id: str,
    caption: str,
    mode: str = "score",
    track_id: str = "",
    lyrics: str = "",
    duration: float = 0.0,
    seed: int = -1,
    include_chords: bool = True,
    include_ins: bool = False,
    output_path: str = "",
    import_to_project: bool = False,
    split_stems: bool = False,
    extract_vocal_midi: bool = False,
) -> str:
    """Generate a full 48kHz song with local ACE Music v1 Flash from the project ABC score or prompt."""
    store_obj = _store()
    flash = _flash_client()
    service = _render_service()
    uploads_dir = _uploads()
    data_dir = _data_dir()
    normalized_mode = str(mode or "").strip().lower()
    if normalized_mode not in {"score", "prompt"}:
        raise ValueError(f"flash mode must be 'score' or 'prompt', got {mode!r}")
    validated_target: Path | None = None
    if output_path.strip():
        validated_target = _validate_mcp_export_output_path(output_path, {".wav"}, "flash export")

    def _start_flash_session_sync() -> dict[str, Any]:
        project = store_obj.get(project_id)
        return start_flash_project_session(
            flash,
            project,
            caption=caption,
            mode=normalized_mode,
            track_id=track_id or None,
            include_chords=include_chords,
            include_ins=include_ins,
            lyrics=lyrics if lyrics else None,
            duration=duration if duration > 0 else None,
            seed=seed if seed >= 0 else None,
            vram=vram_manager,
        )

    started = await asyncio.to_thread(_start_flash_session_sync)
    session_obj = started["session"]
    session_id = str(session_obj.get("session_id") or session_obj.get("id") or "")
    target = validated_target if validated_target is not None else (data_dir / "exports" / f"flash_{session_id[:12]}.wav")
    completed = await asyncio.to_thread(flash.wait_and_download, session_id, target, fmt="wav")
    payload: dict[str, Any] = {
        "session": started["session"],
        "result": completed,
        "meta": started.get("meta"),
    }
    if import_to_project:
        imported = await asyncio.to_thread(
            _import_flash_session_locked,
            flash,
            store_obj,
            service,
            project_id,
            session_id,
            uploads_dir,
            split_stems=split_stems,
            extract_vocal_midi=extract_vocal_midi,
        )
        media_entry = await asyncio.to_thread(core_media_entry, imported["audio_path"])
        await asyncio.to_thread(notify_media, media_entry, "created")
        payload["track"] = imported["track"].model_dump(mode="json")
        payload["clip"] = imported["clip"].model_dump(mode="json")
        if imported["separation_job"] is not None:
            sep_res = await _await_mcp_render(
                service.run_separation(imported["separation_job"].id, imported["separation_job"].source_audio or ""),
                imported["separation_job"],
            )
            await _notify_project_id_async(project_id)
            payload["separation_job"] = await render_job_payload(sep_res)
    return dumps(payload)


async def flash_import_session(project_id: str, session_id: str, track_name: str = "", start_ticks: int = 0, split_stems: bool = False, extract_vocal_midi: bool = False) -> str:
    """Import a completed ACE Music Flash session WAV into an BDF Studio accompaniment track and optionally split stems & extract vocal MIDI."""
    store_obj = _store()
    flash = _flash_client()
    service = _render_service()
    uploads_dir = _uploads()
    imported = await asyncio.to_thread(
        _import_flash_session_locked,
        flash,
        store_obj,
        service,
        project_id,
        session_id,
        uploads_dir,
        track_name=track_name,
        start_ticks=start_ticks,
        split_stems=split_stems,
        extract_vocal_midi=extract_vocal_midi,
    )
    media_entry = await asyncio.to_thread(core_media_entry, imported["audio_path"])
    await asyncio.to_thread(notify_media, media_entry, "created")
    payload: dict[str, Any] = {
        "track": imported["track"].model_dump(mode="json"),
        "clip": imported["clip"].model_dump(mode="json"),
        "audio_path": str(imported["audio_path"]),
    }
    if imported["separation_job"] is not None:
        sep_res = await _await_mcp_render(
            service.run_separation(imported["separation_job"].id, imported["separation_job"].source_audio or ""),
            imported["separation_job"],
        )
        await _notify_project_id_async(project_id)
        payload["separation_job"] = await render_job_payload(sep_res)
    return dumps(payload)


def _format_host_authority(host: str) -> str:
    raw = str(host or "").strip() or "127.0.0.1"
    stripped = raw.strip("[]")
    try:
        addr = ipaddress.ip_address(stripped)
        if addr.version == 6:
            return f"[{addr.compressed}]"
        return str(addr)
    except ValueError:
        return raw


def build_transport_security_settings(host: str = "127.0.0.1", port: int = 8788):
    from mcp.server.transport_security import TransportSecuritySettings

    authority = _format_host_authority(host)
    candidates = ["127.0.0.1", "localhost", "[::1]", authority]
    if authority.lower() != authority:
        candidates.append(authority.lower())
    authorities: list[str] = []
    for item in candidates:
        if item not in authorities:
            authorities.append(item)

    allowed_hosts: list[str] = []
    allowed_origins: list[str] = []
    for item in authorities:
        for host_entry in (item, f"{item}:{int(port)}"):
            if host_entry not in allowed_hosts:
                allowed_hosts.append(host_entry)
        for scheme in ("http", "https"):
            for origin_entry in (f"{scheme}://{item}", f"{scheme}://{item}:{int(port)}"):
                if origin_entry not in allowed_origins:
                    allowed_origins.append(origin_entry)

    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )


def _apply_catalog_descriptions_to_legacy_tools(mcp) -> None:
    try:
        from bdf_studio.mcp_catalog import get_catalog

        catalog = get_catalog()
    except Exception:
        return
    tools_map = getattr(mcp._tool_manager, "_tools", None)
    if not isinstance(tools_map, dict):
        return
    for name, tool_obj in tools_map.items():
        entry = catalog.get(name)
        if entry is None:
            continue
        desc = entry.summary
        if entry.when_to_use:
            desc = f"{desc} Use when: {entry.when_to_use}"
        tool_obj.description = desc


def build_mcp_server(
    host: str = "127.0.0.1",
    port: int = 8788,
    *,
    legacy_tools: bool | None = None,
):
    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.server.fastmcp.utilities.func_metadata import ArgModelBase
        from pydantic import ConfigDict
    except ImportError as exc:
        raise RuntimeError("install the `mcp` Python package to run bdf-mcp") from exc

    argument_model_config = dict(ArgModelBase.model_config)
    argument_model_config["extra"] = "forbid"
    ArgModelBase.model_config = ConfigDict(**argument_model_config)
    transport_security = build_transport_security_settings(host=host, port=port)
    mcp = FastMCP("BDF Studio", host=host, port=port, transport_security=transport_security)

    if legacy_tools is None:
        raw_legacy = (env_get("BDF_STUDIO_MCP_LEGACY_TOOLS", "") or "").strip().lower()
        legacy_tools = raw_legacy in {"1", "true", "yes"}

    if not legacy_tools:
        from bdf_studio.mcp_gateway import register_gateway_tools

        register_gateway_tools(mcp)
        return mcp

    mcp.tool()(create_project)
    mcp.tool()(get_project_summary)
    mcp.tool()(musical_convert)
    mcp.tool()(list_projects)
    mcp.tool()(get_project)
    mcp.tool()(save_midi_sample)
    mcp.tool()(save_vocal_sample)
    mcp.tool()(save_arrangement_sample)
    mcp.tool()(save_audio_sample)
    mcp.tool()(save_video_sample)
    mcp.tool()(insert_audio_sample)
    mcp.tool()(insert_video_sample)
    mcp.tool()(list_sample_clips)
    mcp.tool()(insert_sample_clip)
    mcp.tool()(delete_sample_clip)
    mcp.tool()(save_project_template)
    mcp.tool()(list_project_templates)
    mcp.tool()(instantiate_project_template)
    mcp.tool()(delete_project_template)
    mcp.tool()(export_project_template)
    mcp.tool()(import_project_template)
    mcp.tool()(list_builtin_project_templates)
    mcp.tool()(create_builtin_project_template)
    mcp.tool()(duplicate_project)
    mcp.tool()(organize_project)
    mcp.tool()(set_mv_style)
    mcp.tool()(render_mv_still)
    mcp.tool()(set_playback_loop)
    mcp.tool()(delete_project)
    mcp.tool()(list_media_files)
    mcp.tool()(list_smart_collections)
    mcp.tool()(save_smart_collection)
    mcp.tool()(delete_smart_media_collection)
    mcp.tool()(filter_media_by_smart_collection)
    mcp.tool()(place_media)
    mcp.tool()(update_media_organization)
    mcp.tool()(rename_media)
    mcp.tool()(delete_media)
    mcp.tool()(add_track)
    mcp.tool()(update_track)
    mcp.tool()(create_bus)
    mcp.tool()(update_bus)
    mcp.tool()(delete_bus)
    mcp.tool()(add_effect)
    mcp.tool()(update_effect)
    mcp.tool()(delete_effect)
    mcp.tool()(list_fx_library)
    mcp.tool()(like_fx)
    mcp.tool()(save_fx_chain)
    mcp.tool()(apply_fx_chain)
    mcp.tool()(rename_fx_chain)
    mcp.tool()(delete_fx_chain)
    mcp.tool()(configure_chord_track_tool)
    mcp.tool()(create_chord_clip)
    mcp.tool()(edit_chord_track)
    mcp.tool()(create_midi_track_tool)
    mcp.tool()(create_midi_clip_tool)
    mcp.tool()(edit_midi_clip)
    mcp.tool()(import_midi_clips_tool)
    mcp.tool()(edit_instrument_unison)
    mcp.tool()(edit_video_track)
    mcp.tool()(external_plugin_capabilities)
    mcp.tool()(scan_external_plugins)
    mcp.tool()(add_external_plugin_effect)
    mcp.tool()(set_external_plugin_parameter)
    mcp.tool()(configure_vocal_unison)
    mcp.tool()(edit_vocal_unison)
    mcp.tool()(create_vocal_doubles)
    mcp.tool()(list_harmony_modes)
    mcp.tool()(create_harmony)
    mcp.tool()(list_pronunciation_candidates)
    mcp.tool()(apply_note_pronunciation)
    mcp.tool()(apply_manual_phonemes)
    mcp.tool()(reset_note_pronunciation)
    mcp.tool()(duplicate_track)
    mcp.tool()(delete_track)
    mcp.tool()(reorder_track)
    mcp.tool()(add_note)
    mcp.tool()(validate_project)
    mcp.tool()(transpose_track)
    mcp.tool()(render_vocal)
    mcp.tool()(get_rendered_f0)
    mcp.tool()(vocal2bgm)
    mcp.tool()(instrument_layer)
    mcp.tool()(add_layer_candidates)
    mcp.tool()(commit_add_layer_candidate)
    mcp.tool()(extract_stem)
    mcp.tool()(cover_generate)
    mcp.tool()(text2music)
    mcp.tool()(list_sound_pool)
    mcp.tool()(rename_sound_pool_entry)
    mcp.tool()(delete_sound_pool_entry)
    mcp.tool()(place_sound_pool_entry)
    mcp.tool()(sound_generate)
    mcp.tool()(parse_speech_storyboard)
    mcp.tool()(get_speech_storyboard)
    mcp.tool()(set_speech_storyboard)
    mcp.tool()(preview_speech_line)
    mcp.tool()(speech_generate)
    mcp.tool()(get_video_composer)
    mcp.tool()(create_video_composer_session)
    mcp.tool()(video_compose_music)
    mcp.tool()(analyze_music_enhancement)
    mcp.tool()(music_enhance)
    mcp.tool()(commit_enhancement)
    mcp.tool()(repaint)
    mcp.tool()(svc_convert)
    mcp.tool()(list_render_jobs)
    mcp.tool()(get_render_job)
    mcp.tool()(cancel_render_job)
    mcp.tool()(separate_stems)
    mcp.tool()(export_project)
    mcp.tool()(export_video)
    mcp.tool()(batch_add_notes)
    mcp.tool()(update_note)
    mcp.tool()(delete_note)
    mcp.tool()(split_note)
    mcp.tool()(insert_melisma)
    mcp.tool()(merge_notes)
    mcp.tool()(ripple_delete_range)
    mcp.tool()(set_expression_lane)
    mcp.tool()(upsert_breath)
    mcp.tool()(delete_breath)
    mcp.tool()(set_clip_color_tool)
    mcp.tool()(upsert_audio_clip)
    mcp.tool()(process_clip)
    mcp.tool()(consolidate_clips)
    mcp.tool()(bounce_in_place)
    mcp.tool()(freeze_track_tool)
    mcp.tool()(unfreeze_track_tool)
    mcp.tool()(warp_clip)
    mcp.tool()(clip_vocal_to_midi)
    mcp.tool()(set_clip_bpm)
    mcp.tool()(vocal_range)
    mcp.tool()(move_vocal_ranges_tool)
    mcp.tool()(paste_vocal_notes_tool)
    mcp.tool()(set_vocal_clip_disabled_tool)
    mcp.tool()(resize_vocal_clip_tool)
    mcp.tool()(split_vocal_clip_tool)
    mcp.tool()(copy_vocal_clip_tool)
    mcp.tool()(paste_vocal_clip_tool)
    mcp.tool()(duplicate_vocal_clip_tool)
    mcp.tool()(delete_vocal_clip_tool)
    mcp.tool()(paste_vocal_note_ranges_tool)
    mcp.tool()(delete_clip_time_range_tool)
    mcp.tool()(set_clip_time_range_disabled_tool)
    mcp.tool()(move_clip_time_range_tool)
    mcp.tool()(move_arrangement_range_tool)
    mcp.tool()(duplicate_arrangement_range_tool)
    mcp.tool()(paste_arrangement_range_tool)
    mcp.tool()(split_clip_time_range_tool)
    mcp.tool()(delete_audio_clip)
    mcp.tool()(set_tempo_map)
    mcp.tool()(set_signature_map)
    mcp.tool()(set_master_volume)
    mcp.tool()(set_room_size)
    mcp.tool()(list_ai_instruments)
    mcp.tool()(create_ai_instrument)
    mcp.tool()(list_voices)
    mcp.tool()(list_voice_library)
    mcp.tool()(like_voice)
    mcp.tool()(record_voice_use)
    mcp.tool()(list_unison_presets)
    mcp.tool()(save_unison_preset)
    mcp.tool()(apply_unison_preset_to_track)
    mcp.tool()(update_unison_preset)
    mcp.tool()(delete_unison_preset)
    mcp.tool()(list_instrument_unison_presets)
    mcp.tool()(save_instrument_unison_preset)
    mcp.tool()(apply_instrument_unison_preset_to_track)
    mcp.tool()(update_instrument_unison_preset)
    mcp.tool()(delete_instrument_unison_preset)
    mcp.tool()(import_voice)
    mcp.tool()(trim_voice)
    mcp.tool()(rename_voice)
    mcp.tool()(delete_voice)
    mcp.tool()(assign_voice)
    mcp.tool()(import_audio_project)
    mcp.tool()(import_midi_project)
    mcp.tool()(import_vocal_midi_into_project)
    mcp.tool()(import_musicxml_into_project)
    mcp.tool()(import_vocal_musicxml_into_project)
    mcp.tool()(import_vocal_ufdata_into_project)
    mcp.tool()(import_score_files_into_project)
    mcp.tool()(import_audio_files_into_project)
    mcp.tool()(import_arrangement_files_into_project)
    mcp.tool()(import_musicxml_project)
    mcp.tool()(import_ufdata_project)
    mcp.tool()(handoff_status)
    mcp.tool()(configure_handoff)
    mcp.tool()(scan_handoff_hotfolder)
    mcp.tool()(export_handoff_package_tool)
    mcp.tool()(prepare_handoff_stems)
    mcp.tool()(prepare_handoff_rendered_vocal)
    mcp.tool()(prepare_handoff_clip)
    mcp.tool()(export_project_abc)
    mcp.tool()(flash_status)
    mcp.tool()(flash_generate_from_score)
    mcp.tool()(flash_import_session)
    mcp.tool()(list_diffsinger_voicebanks)
    mcp.tool()(list_diffsinger_catalog)
    mcp.tool()(install_diffsinger_catalog_item)
    mcp.tool()(import_diffsinger_voicebank)
    mcp.tool()(set_track_vocal_engine)
    mcp.tool()(predict_diffsinger_pitch)
    mcp.tool()(bake_diffsinger_pitch)
    mcp.tool()(set_diffsinger_voice_mix)
    mcp.tool()(apply_diffsinger_predicted_phonemes)
    mcp.tool()(list_soundfont_catalog)
    mcp.tool()(install_soundfont_catalog_item)
    mcp.tool()(import_svp_project)
    mcp.tool()(system_diagnostics)
    _apply_catalog_descriptions_to_legacy_tools(mcp)
    return mcp


def main() -> None:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(prog="bdf-mcp")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument(
        "--legacy-tools",
        action="store_true",
        default=False,
        help="Expose all legacy flat tools directly instead of the default 3-tool progressive-disclosure gateway.",
    )
    args = parser.parse_args()
    _ensure_runtime()
    mcp = build_mcp_server(
        host=args.host,
        port=args.port,
        legacy_tools=(True if args.legacy_tools else None),
    )
    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        token = (env_get("BDF_STUDIO_API_TOKEN", "") or "").strip()
        is_loopback_host = str(args.host or "").strip().lower().strip("[]") in {"127.0.0.1", "localhost", "::1"}
        if not is_loopback_host and not token:
            raise SystemExit("streamable-http MCP on a non-loopback host requires BDF_STUDIO_API_TOKEN")
        if token:
            import hmac

            import uvicorn
            from starlette.responses import JSONResponse

            starlette_app = mcp.streamable_http_app()

            async def _auth_asgi(scope, receive, send):
                if scope.get("type") == "http":
                    headers = {
                        k.decode("latin-1").lower(): v.decode("latin-1")
                        for k, v in (scope.get("headers") or ())
                    }
                    provided = headers.get("x-bdf-studio-token", "").strip()
                    if not provided:
                        auth_header = headers.get("authorization", "").strip()
                        if auth_header.lower().startswith("bearer "):
                            provided = auth_header[7:].strip()
                    if not provided or not hmac.compare_digest(provided, token):
                        response = JSONResponse(
                            {"error": "unauthorized: valid X-BDF-Studio-Token or Bearer token required"},
                            status_code=401,
                        )
                        await response(scope, receive, send)
                        return
                await starlette_app(scope, receive, send)

            uvicorn.run(_auth_asgi, host=args.host, port=args.port, log_level="warning", **uvicorn_loop_options())
        else:
            import uvicorn

            uvicorn.run(mcp.streamable_http_app(), host=args.host, port=args.port, log_level="info", **uvicorn_loop_options())


if __name__ == "__main__":
    main()

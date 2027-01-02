from __future__ import annotations

import argparse
import asyncio
import errno
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import shutil
import socket
import struct
import tempfile
import threading
import time
import urllib.parse
import webbrowser
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

import soundfile as sf
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, field_validator
from starlette.routing import Match

from bdf_studio import __version__
from bdf_studio.core.audio_editing import (
    auto_analyze_long_clip_tempo,
    coerce_warp_marker_payloads,
    process_audio_clip,
    reset_clip_warp_markers,
    retarget_warp_markers_for_tempo_change,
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
    decoded_audio_cache,
    delete_audio_source_and_orphaned_decode_cache,
    place_imported_audio_file_batch,
    probe_audio_file,
    validate_audio_import_filename,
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
    validate_chord_track,
)
from bdf_studio.core.consolidation import consolidate_project_clips, consolidate_track_clips
from bdf_studio.core.demo_projects import build_studio_demo_project
from bdf_studio.core.desktop_files import (
    copy_file_atomic,
    validate_export_target,
    validate_readable_file,
)
from bdf_studio.core.desktop_logging import (
    desktop_log_path,
    open_directory_in_file_manager,
    read_log_tail,
    redact_log_text,
)
from bdf_studio.core.editing import add_effect as add_effect_operation
from bdf_studio.core.editing import create_bus as create_bus_operation
from bdf_studio.core.editing import (
    create_vocal_doubles,
    insert_melismatic_note,
    ripple_delete_time_range,
)
from bdf_studio.core.editing import delete_bus as delete_bus_operation
from bdf_studio.core.editing import delete_effect as delete_effect_operation
from bdf_studio.core.editing import merge_notes as merge_notes_operation
from bdf_studio.core.editing import set_clip_color as set_clip_color_operation
from bdf_studio.core.editing import split_note as split_note_operation
from bdf_studio.core.editing import update_bus as update_bus_operation
from bdf_studio.core.editing import update_effect as update_effect_operation
from bdf_studio.core.editing import update_note as editing_update_note
from bdf_studio.core.editing import update_track as update_track_operation
from bdf_studio.core.freeze import FrozenTrackLockError, validate_frozen_tracks
from bdf_studio.core.freeze_ops import freeze_track, unfreeze_track
from bdf_studio.core.fx_library import (
    apply_chain_to_project,
    delete_user_chain,
    library_payload,
    library_root,
    record_effect_use,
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
    delete_smart_collection,
    load_smart_collections,
    media_display_name,
    media_library_lock,
    projects_using_media,
    upsert_smart_collection,
)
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
    CLIP_VOCAL_CONTROL_LANES,
    AudioClip,
    Note,
    Project,
    RenderMode,
    Track,
    TrackType,
    clear_orphaned_media_render_path,
    effective_note_language,
    ensure_track_vocal_clip_integrity,
    new_id,
    set_project_master_volume,
    set_project_room_size,
)
from bdf_studio.core.musicxml_imports import place_imported_musicxml_project
from bdf_studio.core.mv_scene import MvScene, project_mv_scene
from bdf_studio.core.mv_timeline import analyze_audio, build_mv_timeline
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
from bdf_studio.core.phonemes import (
    PhonemeError,
    ensure_ordered_note_phonemes,
    timed_phonemes,
    tokens_from_symbols,
    track_allows_flexible_phoneme_timing,
)
from bdf_studio.core.platform_utils import (
    atomic_write_text,
    configure_utf8_stdio,
    env_get,
    read_text_shared,
    safe_project_id,
    sanitize_filename_component,
    sanitize_windows_verbatim_runtime_paths,
    uvicorn_loop_options,
)
from bdf_studio.core.project_store import (
    CorruptProjectError,
    ProjectStore,
    normalize_project_folders,
    normalize_project_tags,
)
from bdf_studio.core.pronunciation import (
    PronunciationError,
    apply_pronunciation_override,
    pronunciation_candidates,
    pronunciation_payload,
    reset_pronunciation_override,
)
from bdf_studio.core.routing import validate_project_routing
from bdf_studio.core.runtime_diagnostics import (
    _redact_string_paths,
    _redact_value,
    collect_runtime_diagnostics,
    redact_runtime_diagnostics,
)
from bdf_studio.core.sample_library import LocalSampleLibrary, SampleInUseError
from bdf_studio.core.score_batch_imports import place_imported_score_file_batch
from bdf_studio.core.score_range import slice_project_score_range
from bdf_studio.core.service_discovery import clear_loopback_discovery, write_loopback_discovery
from bdf_studio.core.templates import (
    MAX_TEMPLATE_PACKAGE_UNCOMPRESSED_BYTES,
    TEMPLATE_PACKAGE_SUFFIX,
    LocalTemplateLibrary,
)
from bdf_studio.core.timing import validate_absolute_beat_anchor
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
from bdf_studio.core.update_check import GitHubUpdateChecker
from bdf_studio.core.video import (
    VIDEO_SUFFIXES,
    configure_video_track,
    detach_video_audio,
    import_video_clip,
    reattach_video_audio,
    replace_video_clip,
    update_video_clip,
    validate_video_track,
)
from bdf_studio.core.video_composer import (
    create_video_composer_session,
    get_video_composer_session,
    prepare_video_music_scoring,
    record_video_composer_generation,
    video_composer_sessions,
)
from bdf_studio.core.vocal_imports import place_imported_vocal_midi_project
from bdf_studio.core.vocal_rendering import (
    RenderedF0CacheError,
    RenderedF0NotFound,
    RenderedF0Stale,
    build_independent_vocal_mix,
    rendered_f0_payload,
)
from bdf_studio.core.voice_library import DEFAULT_PREMADE_VOICE_ID, PREMADE_VOICE_ROOT, VoiceLibrary
from bdf_studio.core.voice_operations import delete_voice_with_project_cleanup
from bdf_studio.engines.acemusic_flash import (
    AceMusicFlashClient,
    FlashRequestError,
    FlashUnavailableError,
    import_flash_session_to_project,
    start_flash_project_session,
)
from bdf_studio.engines.base import EngineUnavailable
from bdf_studio.engines.fluidsynth import fluidsynth_status
from bdf_studio.engines.plugins import (
    PluginHostError,
    plugin_capabilities,
    scan_plugin_directories,
    set_remote_mode_provider,
)
from bdf_studio.engines.vram import VRAMBusyError, vram_manager
from bdf_studio.exporters.abc_score import export_abc_file, project_to_abc
from bdf_studio.exporters.master import _resolve as _resolve_export_media_path
from bdf_studio.exporters.master import (
    export_compressed_master,
    export_master_wav,
    export_media_root_fence,
    export_stems_zip,
)
from bdf_studio.exporters.midi_lrc import export_lrc, export_midi
from bdf_studio.exporters.mv_video import VIDEO_SUFFIXES as MV_VIDEO_SUFFIXES
from bdf_studio.exporters.mv_video import export_mv_video
from bdf_studio.exporters.svp import export_svp
from bdf_studio.exporters.ufdata import export_ufdata
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.exporters.video import VideoExportSettings, export_project_video
from bdf_studio.exporters.vpr import export_vpr
from bdf_studio.importers.audio import project_from_audio, release_cached_transcription_models
from bdf_studio.importers.midi import import_midi
from bdf_studio.importers.musicxml import import_musicxml
from bdf_studio.importers.svp import import_svp
from bdf_studio.importers.ufdata import import_ufdata
from bdf_studio.importers.ustx import import_ustx

from .bootstrap_manager import BootstrapInstallManager
from .events import event_bus
from .render_service import RenderService, async_project_mutation_lock
from .render_service import project_mutation_lock as store_project_mutation_lock

sanitize_windows_verbatim_runtime_paths()
logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]
DATA = Path(env_get("BDF_STUDIO_DATA_DIR", ROOT / "data"))
PROJECTS = DATA / "projects"
RENDERS = DATA / "renders"
UPLOADS = DATA / "uploads"
VOICES = DATA / "voices"
INSTRUMENTS = DATA / "instruments"
EXPORTS = DATA / "exports"
TEMPLATES = DATA / "templates"
TEMPLATE_INSTANCES = DATA / "template_instances"
TEMPLATE_EXPORTS = DATA / "template_exports"
SAMPLES = DATA / "samples"
for directory in (PROJECTS, RENDERS, UPLOADS, VOICES, INSTRUMENTS, EXPORTS, TEMPLATES, TEMPLATE_INSTANCES, TEMPLATE_EXPORTS, SAMPLES):
    directory.mkdir(parents=True, exist_ok=True)

store = ProjectStore(PROJECTS)
flash_client = AceMusicFlashClient()
render_service = RenderService(store, RENDERS, flash_client=flash_client)


def _publish_handoff_event(event: dict[str, Any]) -> None:
    event_bus.publish("handoff", event)


handoff_service = HandoffService(DATA, event_callback=_publish_handoff_event)


handoff_mirror_executor: ThreadPoolExecutor | None = None
handoff_mirror_executor_lock = threading.Lock()
_HANDOFF_MIRROR_MAX_PENDING = 64
_handoff_mirror_slots = threading.BoundedSemaphore(_HANDOFF_MIRROR_MAX_PENDING)


def _perform_completed_render_mirror(job) -> None:
    try:
        project = store.get(job.project_id)
        handoff_service.mirror_completed_render(job, project)
    except Exception as exc:
        handoff_service.record_error("mirror_render", exc)
    finally:
        try:
            _handoff_mirror_slots.release()
        except ValueError:
            pass


def _mirror_completed_render_job(job) -> None:
    # Render completion is published on the server event loop. Copying potentially
    # large render output must not occupy that loop, especially if the configured
    # disk is slow; mirror failures/results are reported asynchronously as events.
    global handoff_mirror_executor
    if not _handoff_mirror_slots.acquire(blocking=False):
        handoff_service.record_error("mirror_render", "handoff mirror queue is full; dropped mirror task")
        return
    with handoff_mirror_executor_lock:
        if handoff_mirror_executor is None:
            handoff_mirror_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bdf-studio-handoff-mirror")
        try:
            handoff_mirror_executor.submit(_perform_completed_render_mirror, job.model_copy(deep=True))
        except RuntimeError:
            _handoff_mirror_slots.release()


render_service.completed_render_output_callback = _mirror_completed_render_job
voice_library = VoiceLibrary(VOICES)
instrument_library = InstrumentLibrary(INSTRUMENTS)
template_library = LocalTemplateLibrary(TEMPLATES, TEMPLATE_INSTANCES, projects_root=PROJECTS)
sample_library = LocalSampleLibrary(SAMPLES, projects_dir=PROJECTS)
def _refresh_engines_after_env_change() -> None:
    render_service.diffsinger_engine.invalidate_worker_routing()
    if hasattr(render_service.vocal_engine, "refresh_repo_from_env"):
        render_service.vocal_engine.refresh_repo_from_env()
    if hasattr(render_service.music_engine, "refresh_repo_from_env"):
        render_service.music_engine.refresh_repo_from_env()
    try:
        from bdf_studio.core.pronunciation import soulx_phoneset

        soulx_phoneset.cache_clear()
    except Exception:
        pass


bootstrap_manager = BootstrapInstallManager(
    ROOT,
    event_bus,
    data_dir=DATA,
    on_completed=_refresh_engines_after_env_change,
    redact_remote_paths=lambda: is_remote_mode(),
)
update_checker = GitHubUpdateChecker(data_dir=DATA, event_bus=event_bus)
_desktop_window_manager: Any = None
_API_TOKEN_OVERRIDE: str | None = None
_REMOTE_MODE_OVERRIDE: bool | None = None
_LOOPBACK_ORIGIN_RE = re.compile(
    r"^https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$|^tauri://localhost$|^https?://tauri\.localhost(?::\d+)?$",
    re.IGNORECASE,
)


def _is_loopback_host(host: str | None) -> bool:
    raw = str(host or "").strip().lower().strip("[]")
    if not raw or raw in {"127.0.0.1", "localhost", "::1"}:
        return raw in {"127.0.0.1", "localhost", "::1"}
    try:
        addr = ipaddress.ip_address(raw)
        if addr.is_loopback:
            return True
        mapped = getattr(addr, "ipv4_mapped", None)
        return bool(mapped is not None and mapped.is_loopback)
    except ValueError:
        return False


def set_runtime_security(api_token: str | None = None, remote_mode: bool | None = None) -> None:
    global _API_TOKEN_OVERRIDE, _REMOTE_MODE_OVERRIDE
    _API_TOKEN_OVERRIDE = api_token.strip() if isinstance(api_token, str) and api_token.strip() else None
    _REMOTE_MODE_OVERRIDE = remote_mode


def get_configured_api_token() -> str:
    if _API_TOKEN_OVERRIDE:
        return _API_TOKEN_OVERRIDE
    return str(env_get("BDF_STUDIO_API_TOKEN", "") or "").strip()


def is_remote_mode() -> bool:
    if _REMOTE_MODE_OVERRIDE is not None:
        return _REMOTE_MODE_OVERRIDE
    return not _is_loopback_host(str(env_get("BDF_STUDIO_HOST", "127.0.0.1") or "127.0.0.1"))


set_remote_mode_provider(is_remote_mode)


def _configured_cors_origins() -> list[str]:
    raw = str(env_get("BDF_STUDIO_CORS_ORIGINS", "") or "").strip()
    if not raw:
        return []
    return [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]


def _extract_host_header_hostname(host_header: str) -> str:
    raw = str(host_header or "").strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end].strip() if end > 1 else ""
    if ":" in raw:
        return raw.rsplit(":", 1)[0].strip()
    return raw


def _configured_cors_hostnames() -> set[str]:
    hosts: set[str] = set()
    for origin in _configured_cors_origins():
        parsed = urllib.parse.urlparse(origin)
        if parsed.hostname:
            hosts.add(parsed.hostname.lower())
    return hosts


def _configured_allowed_hostnames() -> set[str]:
    raw = str(env_get("BDF_STUDIO_ALLOWED_HOSTS", "") or "").strip()
    if not raw:
        return set()
    return {
        _extract_host_header_hostname(item)
        for item in raw.split(",")
        if _extract_host_header_hostname(item)
    }


def _local_interface_hostnames() -> set[str]:
    hosts: set[str] = set()
    bind_host = str(env_get("BDF_STUDIO_HOST", "127.0.0.1") or "").strip().lower().strip("[]")
    if bind_host and bind_host not in {"0.0.0.0", "::", "*"}:
        hosts.add(bind_host)
    if _RUNTIME_BIND_TARGET is not None:
        rt_host = str(_RUNTIME_BIND_TARGET[0] or "").strip().lower().strip("[]")
        if rt_host and rt_host not in {"0.0.0.0", "::", "*"}:
            hosts.add(rt_host)
    try:
        hostname = socket.gethostname().strip().lower()
        if hostname:
            hosts.add(hostname)
            for info in socket.getaddrinfo(hostname, None):
                ip = str(info[4][0] or "").strip().lower()
                if ip:
                    hosts.add(ip.split("%", 1)[0])
    except OSError:
        pass
    return hosts


def _remote_hostname_is_allowed(hostname: str, request: Request) -> bool:
    if not hostname:
        return False
    if _is_loopback_host(hostname):
        return True
    if hostname == "testserver" and request.client and request.client.host == "testclient":
        return True
    if hostname == "test" and request.client and request.client.host == "127.0.0.1" and request.client.port == 123:
        return True
    if hostname in _configured_cors_hostnames() or hostname in _configured_allowed_hostnames():
        return True
    if hostname in _local_interface_hostnames():
        return True
    return False


def _host_header_is_allowed(request: Request) -> bool:
    host_header = str(request.headers.get("host") or "").strip()
    if not host_header:
        return True
    hostname = _extract_host_header_hostname(host_header)
    if not hostname:
        return False
    if is_remote_mode():
        return _remote_hostname_is_allowed(hostname, request)
    if _is_loopback_host(hostname):
        return True
    if hostname == "testserver" and request.client and request.client.host == "testclient":
        return True
    if hostname == "test" and request.client and request.client.host == "127.0.0.1" and request.client.port == 123:
        return True
    if hostname in _configured_cors_hostnames():
        return True
    return False


def _origin_is_allowed(origin: str, request: Request) -> bool:
    cleaned = origin.strip().rstrip("/")
    if not cleaned or cleaned.lower() == "null":
        return False
    if _LOOPBACK_ORIGIN_RE.match(cleaned):
        return True
    if cleaned in _configured_cors_origins():
        return True
    if is_remote_mode():
        parsed = urllib.parse.urlparse(cleaned)
        if parsed.scheme.lower() not in {"http", "https"}:
            return False
        origin_host = (parsed.hostname or "").strip().lower()
        if not _remote_hostname_is_allowed(origin_host, request):
            return False
        host_header = str(request.headers.get("host") or "").strip().lower()
        if host_header and cleaned.lower() in {f"http://{host_header}", f"https://{host_header}"}:
            return True
    return False


def _extract_api_token_from_request(request: Request) -> str:
    auth_header = str(request.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if candidate:
            return candidate
    header_token = str(request.headers.get("x-bdf-studio-token") or "").strip()
    if header_token:
        return header_token
    cookie_token = str(request.cookies.get("bdf_studio_token") or "").strip()
    if cookie_token:
        return cookie_token
    return str(request.query_params.get("token") or "").strip()


def set_desktop_window_manager(manager: Any | None) -> None:
    global _desktop_window_manager
    _desktop_window_manager = manager

@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Single startup/shutdown entry point (replaces deprecated @app.on_event).

    The hooks themselves keep their historical names so tests and scripts can
    still await recover_interrupted_render_jobs() / shutdown_render_queue()
    directly; they are resolved lazily here, after the module finishes importing.
    """
    await recover_interrupted_render_jobs()
    try:
        yield
    finally:
        await shutdown_render_queue()


app = FastAPI(title="BDF Studio", version=__version__, lifespan=lifespan)
app.mount("/renders", StaticFiles(directory=str(RENDERS)), name="renders")
app.mount("/uploads", StaticFiles(directory=str(UPLOADS)), name="uploads")

_PROJECT_MUTATION_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
project_mutation_lock = threading.Lock()


def should_serialize_project_mutation(method: str, path: str) -> bool:
    """Return whether an HTTP request can mutate an existing project document.

    The lock is deliberately bounded to server-side project writes. Project creation
    and read-only traffic do not need it; render-job creation is excluded because the
    neural/render work itself happens asynchronously after enqueue. Commit endpoints
    under `/render/.../commit` do mutate the arrangement synchronously and therefore
    remain serialized. Heavy edits/imports are not excluded: they are exactly the
    load-mutate-save transactions that must not overwrite one another.
    """
    if method.upper() not in _PROJECT_MUTATION_METHODS:
        return False
    parts = [part for part in path.split("/") if part]
    if len(parts) < 3 or parts[:2] != ["api", "projects"]:
        return False
    # Collection creation creates a new document rather than racing writers of an
    # existing one. Literal creation subpaths have the same shape as a project id,
    # so exclude them before interpreting parts[2] as an id.
    if parts[2] in {"studio-demo", "builtin-templates"}:
        return False
    if len(parts) == 3:
        return True
    rest = parts[3:]
    if rest[0] == "duplicate":
        return False
    if rest[0] == "render" and (not rest or rest[-1] != "commit"):
        return False
    if rest[-1] in {"independent-vocal-mix", "predict-pitch"}:
        return False
    if rest[0] == "export":
        return False
    if rest[0] == "flash" and rest[-1] != "import":
        return False
    if len(rest) >= 2 and rest[0] == "speech" and rest[1] in {"parse", "preview-line"}:
        return False
    return True


def _project_id_for_serialized_mutation(method: str, path: str) -> str | None:
    if not should_serialize_project_mutation(method, path):
        return None
    parts = [part for part in path.split("/") if part]
    return parts[2] if len(parts) >= 3 and parts[:2] == ["api", "projects"] else None


@app.middleware("http")
async def serialize_existing_project_mutations(request: Request, call_next):
    """Serialize existing-project write transactions across HTTP, RenderService, and MCP.

    Uses the shared per-project reentrant/file lock via cooperative polling so
    FastAPI HTTP mutations cannot overwrite concurrent RenderService job commits
    or MCP/CLI edits while avoiding threadpool reentrancy deadlocks.
    """
    project_id = _project_id_for_serialized_mutation(request.method, request.url.path)
    if not project_id:
        return await call_next(request)
    try:
        safe_id = safe_project_id(project_id)
    except ValueError:
        return JSONResponse({"detail": "Invalid project id"}, status_code=400)
    async with async_project_mutation_lock(store, safe_id):
        return await call_next(request)


_ACTIVE_UPLOAD_EXTENSIONS = frozenset(
    {".html", ".htm", ".xhtml", ".xht", ".svg", ".svgz", ".js", ".mjs", ".cjs", ".xml", ".xsl", ".swf"}
)
_UPLOAD_TIER_LIMITS = {
    "score": 50 * 1024 * 1024,
    "voice": 50 * 1024 * 1024,
    "media": 512 * 1024 * 1024,
    "archive": 512 * 1024 * 1024,
}
MAX_USTX_PACKAGE_MEMBERS = 1024
MAX_USTX_PACKAGE_UNCOMPRESSED_BYTES = 512 * 1024 * 1024


def _max_upload_bytes(tier: str = "media") -> int:
    default_limit = _UPLOAD_TIER_LIMITS.get(tier, 512 * 1024 * 1024)
    raw = str(env_get("BDF_STUDIO_MAX_UPLOAD_MB", "") or "").strip()
    if not raw:
        return default_limit
    try:
        mb = float(raw)
    except ValueError:
        return default_limit
    if not math.isfinite(mb) or mb <= 0:
        return default_limit
    override_bytes = max(1, int(mb * 1024 * 1024))
    if tier in {"score", "voice"}:
        return min(default_limit, override_bytes)
    return override_bytes


async def _stream_upload_to_path(
    upload: UploadFile,
    destination: Path,
    max_bytes: int,
    *,
    chunk_size: int = 256 * 1024,
) -> int:
    total = 0
    try:
        with destination.open("wb") as handle:
            while True:
                chunk = await upload.read(chunk_size)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    limit_label = (
                        f"{max_bytes // (1024 * 1024)} MiB"
                        if max_bytes >= 1024 * 1024
                        else f"{max_bytes} bytes"
                    )
                    raise HTTPException(413, f"uploaded file exceeds the {limit_label} limit")
                handle.write(chunk)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return total


def _safe_upload_tempfile_suffix(suffix: str) -> str:
    lower = str(suffix or "").lower()
    if lower == TEMPLATE_PACKAGE_SUFFIX.lower() or re.fullmatch(r"\.[a-z0-9]{1,8}", lower):
        return lower
    return ".bin"


async def _stream_upload_to_tempfile(
    upload: UploadFile,
    *,
    suffix: str,
    max_bytes: int,
    prefix: str = "bdf-studio-upload-",
    directory: Path | None = None,
) -> Path:
    safe_suffix = _safe_upload_tempfile_suffix(suffix)
    with tempfile.NamedTemporaryFile(
        prefix=prefix,
        suffix=safe_suffix,
        dir=str(directory) if directory is not None else None,
        delete=False,
    ) as tmp:
        tmp_path = Path(tmp.name)
    try:
        await _stream_upload_to_path(upload, tmp_path, max_bytes)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def _has_non_loopback_forwarded_header(request: Request) -> bool:
    for header in ("x-forwarded-for", "x-real-ip", "forwarded"):
        raw = str(request.headers.get(header) or "").strip()
        if not raw:
            continue
        if header == "x-forwarded-for":
            parts = [part.strip() for part in raw.split(",") if part.strip()]
            if any(not _is_loopback_host(part) for part in parts):
                return True
        elif header == "x-real-ip":
            if not _is_loopback_host(raw):
                return True
        else:
            matches = re.findall(r'for="?([^";,\s]+)', raw, flags=re.IGNORECASE)
            if not matches:
                return True
            for candidate in matches:
                host_only = (
                    candidate.split(":", 1)[0]
                    if (candidate.count(":") == 1 and not candidate.startswith("["))
                    else candidate
                )
                if host_only.startswith("[") and "]" in host_only:
                    host_only = host_only[1 : host_only.index("]")]
                if not _is_loopback_host(host_only):
                    return True
    return False


def _active_desktop_security_token() -> str:
    if _desktop_window_manager is not None:
        token = str(getattr(_desktop_window_manager, "security_token", "") or "").strip()
        if token:
            return token
    if env_get("BDF_STUDIO_DESKTOP_SHELL", "").strip().lower() == "tauri":
        return str(env_get("BDF_STUDIO_DESKTOP_TOKEN", "") or "").strip()
    return ""


def _require_local_or_remote_plugins_allowed() -> None:
    if is_remote_mode() and str(env_get("BDF_STUDIO_ALLOW_REMOTE_PLUGINS", "") or "").strip().lower() not in {
        "1", "true", "yes",
    }:
        raise HTTPException(
            403,
            "native plug-in scanning/mounting is disabled in remote mode; set BDF_STUDIO_ALLOW_REMOTE_PLUGINS=1 on the host to allow",
        )


def _import_midi_safe(
    path: Path,
    *,
    title: str | None = None,
    general_midi: bool = False,
    split_polyphony: bool = False,
) -> Project:
    try:
        return import_midi(path, title=title, general_midi=general_midi, split_polyphony=split_polyphony)
    except (EOFError, OSError, RuntimeError, TypeError, ValueError, KeyError, struct.error, ArithmeticError) as exc:
        raise HTTPException(422, f"invalid MIDI file: {exc}") from exc


_DEFAULT_MAX_JSON_BODY_BYTES = 10 * 1024 * 1024


def _max_json_body_bytes() -> int:
    raw = str(env_get("BDF_STUDIO_MAX_JSON_MB", "") or "").strip()
    if not raw:
        return _DEFAULT_MAX_JSON_BODY_BYTES
    try:
        mb = float(raw)
    except ValueError:
        return _DEFAULT_MAX_JSON_BODY_BYTES
    if not math.isfinite(mb) or mb <= 0:
        return _DEFAULT_MAX_JSON_BODY_BYTES
    return max(1024, int(mb * 1024 * 1024))


def _api_path_matches_any_route(path: str) -> bool:
    scope = {"type": "http", "path": path, "method": "GET", "root_path": ""}
    for route in app.router.routes:
        if getattr(route, "name", None) == "frontend":
            continue
        match, _ = route.matches(scope)
        if match in {Match.FULL, Match.PARTIAL}:
            return True
    return False


async def _drain_small_request_body(request: Request, limit: int = 65536) -> None:
    if request.method.upper() not in {"POST", "PUT", "PATCH"}:
        return
    raw_cl = str(request.headers.get("content-length") or "").strip()
    if raw_cl.isdigit() and int(raw_cl) > limit:
        return
    try:
        seen = 0
        async for chunk in request.stream():
            seen += len(chunk)
            if seen > limit:
                break
    except Exception:
        pass


@app.middleware("http")
async def _api_security_middleware(request: Request, call_next):
    path = request.url.path or "/"
    protected = (
        path.startswith("/api/")
        or path.startswith("/uploads/")
        or path.startswith("/renders/")
        or path in {"/docs", "/redoc", "/openapi.json"}
    )
    if not protected:
        return await call_next(request)

    if not _host_header_is_allowed(request):
        await _drain_small_request_body(request)
        return JSONResponse({"detail": "invalid Host header"}, status_code=403)

    origin = request.headers.get("origin")
    if origin is not None and not _origin_is_allowed(origin, request):
        await _drain_small_request_body(request)
        return JSONResponse({"detail": "cross-origin API request rejected"}, status_code=403)

    if path.startswith("/api/internal/") and request.method.upper() != "OPTIONS":
        allow_remote_internal = str(env_get("BDF_STUDIO_ALLOW_REMOTE_INTERNAL", "") or "").strip().lower() in {
            "1", "true", "yes",
        }
        client_host = request.client.host if request.client else ""
        remote_client = (
            is_remote_mode()
            or (client_host != "testclient" and not _is_loopback_host(client_host))
            or _has_non_loopback_forwarded_header(request)
        )
        if remote_client and not allow_remote_internal:
            await _drain_small_request_body(request)
            return JSONResponse({"detail": "internal endpoints are restricted to loopback hosts"}, status_code=403)
        if remote_client and not get_configured_api_token():
            desktop_token = _active_desktop_security_token()
            supplied_desktop = request.headers.get(DESKTOP_FILE_TOKEN_HEADER, "")
            if not desktop_token or not hmac.compare_digest(supplied_desktop, desktop_token):
                await _drain_small_request_body(request)
                return JSONResponse({"detail": "desktop or API authentication token required"}, status_code=403)

    configured_token = get_configured_api_token()
    if (
        is_remote_mode()
        and _REMOTE_MODE_OVERRIDE is None
        and not configured_token
        and request.method.upper() != "OPTIONS"
        and path != "/api/health"
    ):
        await _drain_small_request_body(request)
        return JSONResponse({"detail": "API authentication token must be configured in remote mode"}, status_code=401)
    if (
        configured_token
        and request.method.upper() != "OPTIONS"
        and path not in {"/api/health", "/api/auth/session"}
    ):
        supplied = _extract_api_token_from_request(request)
        if not supplied or not hmac.compare_digest(supplied, configured_token):
            await _drain_small_request_body(request)
            return JSONResponse({"detail": "API authentication token required"}, status_code=401)

    if path.startswith("/api/") and request.method.upper() in {"POST", "PUT", "PATCH"}:
        content_type = str(request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        is_upload_body = content_type.startswith("multipart/") or content_type == "application/octet-stream"
        if not is_upload_body:
            max_json = _max_json_body_bytes()
            raw_cl = str(request.headers.get("content-length") or "").strip()
            if raw_cl.isdigit() and int(raw_cl) > max_json:
                return JSONResponse(
                    {"detail": f"JSON request body exceeds the {max_json // (1024 * 1024)} MiB limit"},
                    status_code=413,
                )
            if content_type in {"", "application/json", "text/plain"} or content_type.endswith("+json"):
                chunks = bytearray()
                async for chunk in request.stream():
                    chunks.extend(chunk)
                    if len(chunks) > max_json:
                        return JSONResponse(
                            {"detail": f"JSON request body exceeds the {max_json // (1024 * 1024)} MiB limit"},
                            status_code=413,
                        )
                request._body = bytes(chunks)

    response = await call_next(request)
    if path.startswith("/api/") and response.status_code == 405 and not _api_path_matches_any_route(path):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    if path.startswith("/uploads/") or path.startswith("/renders/"):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "sandbox"
        suffix = Path(urllib.parse.unquote(path)).suffix.lower()
        if suffix in _ACTIVE_UPLOAD_EXTENSIONS and 200 <= response.status_code < 400:
            response.headers["Content-Disposition"] = "attachment"
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=_configured_cors_origins(),
    allow_origin_regex=_LOOPBACK_ORIGIN_RE.pattern,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


@app.post("/api/auth/session")
async def create_auth_session(request: Request) -> Response:
    configured_token = get_configured_api_token()
    candidate = _extract_api_token_from_request(request)
    if not candidate:
        try:
            body = await request.json()
            if isinstance(body, dict) and isinstance(body.get("token"), str):
                candidate = body["token"].strip()
        except Exception:
            pass
    if configured_token and (not candidate or not hmac.compare_digest(candidate, configured_token)):
        return JSONResponse({"detail": "invalid API authentication token"}, status_code=401)
    response = JSONResponse({"ok": True, "authenticated": True})
    if configured_token:
        response.set_cookie(
            key="bdf_studio_token",
            value=configured_token,
            httponly=True,
            samesite="lax",
            path="/",
        )
    return response


def _sanitize_validation_error_value(value: Any) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, dict):
        return {str(k): _sanitize_validation_error_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_validation_error_value(item) for item in value]
    return str(value)


@app.exception_handler(RequestValidationError)
async def _handle_request_validation_error(_request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": _sanitize_validation_error_value(exc.errors())})


@app.exception_handler(CorruptProjectError)
async def corrupt_project_error_as_validation_response(_request: Request, exc: CorruptProjectError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(FrozenTrackLockError)
async def frozen_track_error_as_validation_response(_request: Request, exc: FrozenTrackLockError):
    # Atomic note/clip/effect endpoints mutate a fresh store object and rely on
    # Project.save for the final invariant. Translate that client-correctable
    # failure into 422; because ProjectStore.get returns a fresh document, the
    # rejected mutation is never committed or left in shared memory.
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(PluginHostError)
async def plugin_host_error_as_validation_response(_request: Request, exc: PluginHostError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(FlashUnavailableError)
async def flash_unavailable_error_response(_request: Request, exc: FlashUnavailableError):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(FlashRequestError)
async def flash_request_error_response(_request: Request, exc: FlashRequestError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


_DISK_FULL_ERRNOS = frozenset({errno.ENOSPC, *( [errno.EDQUOT] if hasattr(errno, "EDQUOT") else [] )})
_READONLY_OR_PERM_ERRNOS = frozenset(
    {
        errno.EACCES,
        errno.EPERM,
        *( [errno.EROFS] if hasattr(errno, "EROFS") else [] ),
    }
)
_DISK_FULL_WINERRORS = frozenset({39, 112})
_READONLY_OR_PERM_WINERRORS = frozenset({5, 19})


def _storage_os_error_to_http_exception(exc: BaseException) -> HTTPException | None:
    if not isinstance(exc, OSError):
        return None
    err = getattr(exc, "errno", None)
    winerr = getattr(exc, "winerror", None)
    if err in _DISK_FULL_ERRNOS or winerr in _DISK_FULL_WINERRORS:
        return HTTPException(
            status_code=507,
            detail="Insufficient disk space: unable to complete storage write.",
        )
    if isinstance(exc, PermissionError) or err in _READONLY_OR_PERM_ERRNOS or winerr in _READONLY_OR_PERM_WINERRORS:
        return HTTPException(
            status_code=507,
            detail="Target storage directory is read-only or write permission was denied.",
        )
    return None


def _reraise_if_storage_os_error(exc: BaseException) -> None:
    mapped = _storage_os_error_to_http_exception(exc)
    if mapped is not None:
        raise mapped from exc


@app.exception_handler(OSError)
async def storage_os_error_response(_request: Request, exc: OSError):
    mapped = _storage_os_error_to_http_exception(exc)
    if mapped is not None:
        return JSONResponse(status_code=mapped.status_code, content={"detail": mapped.detail})
    return JSONResponse(status_code=500, content={"detail": "Internal storage or operating system error."})


_RUNTIME_BIND_TARGET: tuple[str, int] | None = None


_DEFAULT_IO_EXECUTOR_MAX_WORKERS = 8
_bounded_io_executor: ThreadPoolExecutor | None = None


async def _install_bounded_io_executor() -> None:
    """Replace asyncio's lazy default ThreadPoolExecutor with a fixed-size pre-warmed pool.

    Python grows the default executor on demand up to min(32, cpu_count + 4) workers and
    never shrinks it; each new worker adds a thread plus a handful of kernel handles, which
    showed up as a slow per-render handle/thread creep in long sessions. Pre-warming the
    bounded pool once at startup keeps the handle/thread count flat for the whole session.
    """
    global _bounded_io_executor
    loop = asyncio.get_running_loop()
    if _bounded_io_executor is not None:
        loop.set_default_executor(_bounded_io_executor)
        return
    executor = ThreadPoolExecutor(max_workers=_DEFAULT_IO_EXECUTOR_MAX_WORKERS, thread_name_prefix="bdf-studio-io")
    _bounded_io_executor = executor
    loop.set_default_executor(executor)
    await asyncio.gather(
        *(loop.run_in_executor(None, time.sleep, 0.02) for _ in range(_DEFAULT_IO_EXECUTOR_MAX_WORKERS))
    )


def _shutdown_bounded_io_executor() -> None:
    global _bounded_io_executor
    executor = _bounded_io_executor
    _bounded_io_executor = None
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=False)


async def recover_interrupted_render_jobs():
    await _install_bounded_io_executor()
    if _RUNTIME_BIND_TARGET is not None:
        write_loopback_discovery(_RUNTIME_BIND_TARGET[0], _RUNTIME_BIND_TARGET[1])
    handoff_service.sync_watcher_state()
    for recovered_job in render_service.recover_interrupted_jobs():
        render_service.enqueue_job(recovered_job.id)


async def shutdown_render_queue():
    global handoff_mirror_executor
    handoff_service.stop_watcher()
    _flush_deferred_generated_wav_cleanup(force=True)
    with handoff_mirror_executor_lock:
        if handoff_mirror_executor is not None:
            handoff_mirror_executor.shutdown(wait=True, cancel_futures=False)
            handoff_mirror_executor = None
    await render_service.shutdown()
    await asyncio.to_thread(bootstrap_manager.cancel)
    _shutdown_bounded_io_executor()
    if _RUNTIME_BIND_TARGET is not None:
        clear_loopback_discovery()


class StrictRequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SystemInstallStartRequest(StrictRequestModel):
    profile: str = "vocal"
    use_china_mirror: bool = False
    install_deps: bool = True
    hf_endpoint: str = ""
    pypi_mirror: str = ""


class SystemEngineEnvUpdateRequest(StrictRequestModel):
    ai_root: str = ""
    reset: bool = False


class DesktopWindowOpenRequest(StrictRequestModel):
    kind: str
    project_id: str | None = None


class DesktopWindowCloseRequest(StrictRequestModel):
    kind: str


class DesktopWindowProjectRequest(StrictRequestModel):
    kind: str
    project_id: str


class DesktopTitleRequest(StrictRequestModel):
    title: str


class DesktopFileDialogRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    directory: str = ""
    allow_multiple: bool = False
    save_filename: str = ""
    file_types: list[str] = Field(default_factory=list)


class DesktopRevealRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    path: str


class DesktopCloseResolveRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    action: str


class DesktopProjectImportRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    path: str
    general_midi: bool = False
    musicxml_mode: str = "auto"
    lyric_verse: str = ""


class DesktopAudioClipImportRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    path: str
    start_ticks: int = 0
    track_id: str | None = None


class DesktopAudioFilesImportRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    paths: list[str]
    start_ticks: int = 0
    track_id: str = ""


class DesktopMidiClipImportRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    path: str
    start_ticks: int = 0
    track_id: str = ""


class DesktopVideoImportRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    path: str
    start_ticks: int = 0
    replace: bool = False


class DesktopExportRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    fmt: str
    target_path: str
    start_ticks: int | None = None
    end_ticks: int | None = None
    range_mode: str = "video"
    file_type: str = "mp4"
    video_codec: str = "h264"
    audio_codec: str = "aac"
    width: int | None = None
    height: int | None = None
    frame_rate: float | None = None
    video_bitrate: str = "8M"
    audio_bitrate: str = "320k"
    use_source_codecs: bool = False
    include_lyrics: bool = True
    include_phonemes: bool = True
    merge_tracks: bool = False
    track_ids: str | None = None


class HandoffSettingsRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    directory: str | None = None
    auto_mirror_renders: bool | None = None
    auto_mirror_exports: bool | None = None
    watch_enabled: bool | None = None


class HandoffProjectRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str


class HandoffRenderedVocalRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    track_id: str


class HandoffClipRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    track_id: str = ""
    kind: Literal["audio", "midi", "vocal", "video"]
    clip_id: str


class DesktopTemplateImportRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    path: str


class DesktopTemplateExportRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    template_id: str
    target_path: str


class BuiltinTemplateProjectCreateRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    locale: str | None = None


class CreateProjectRequest(StrictRequestModel):
    title: str = "Untitled BDF Studio Project"


class TemplateSaveRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)


class TemplateInstantiateRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None


class MidiSampleSaveRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    clip_id: str
    name: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)


class VocalSampleSaveRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    track_id: str
    clip_id: str
    name: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)


class SampleInsertRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    target_track_id: str
    start_ticks: StrictInt = Field(ge=0)


class ArrangementSampleSaveRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    track_id: str
    start_ticks: StrictInt = Field(ge=0)
    end_ticks: StrictInt = Field(gt=0)
    name: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)


class ProjectOrganizationRequest(StrictRequestModel):
    pinned: bool | None = None
    tags: list[str] | None = None
    folders: list[str] | str | None = None


class CreateTrackRequest(StrictRequestModel):
    name: str
    type: TrackType = TrackType.VOCAL
    language: str = "zh"
    color: str = "#7c5cff"
    vocal_engine: Literal["auto", "soulx", "diffsinger"] = "auto"
    diffsinger_voicebank_id: str = ""
    diffsinger_vocoder_id: str = ""
    diffsinger_speaker_mix: dict[str, float] = Field(default_factory=dict)
    diffsinger_steps: int | None = Field(default=None, ge=1, le=200)
    diffsinger_quality: Literal["draft", "balanced", "hq"] | None = None
    diffsinger_depth: float = Field(default=1.0, ge=0.0, le=1.0)
    diffsinger_language: str = ""

    @field_validator("diffsinger_speaker_mix")
    @classmethod
    def valid_diffsinger_speaker_mix(cls, value: dict[str, float]) -> dict[str, float]:
        cleaned: dict[str, float] = {}
        for spk_name, weight in (value or {}).items():
            w = float(weight)
            if not math.isfinite(w) or w < 0.0:
                raise ValueError("diffsinger_speaker_mix weights must be finite and non-negative")
            key = str(spk_name).strip()
            if key:
                cleaned[key] = w
        return cleaned


class DiffSingerImportPathRequest(StrictRequestModel):
    path: str = Field(min_length=1, max_length=2048)
    kind: Literal["auto", "voicebank", "vocoder"] = "auto"


class DiffSingerPredictPitchRequest(StrictRequestModel):
    voicebank_id: str = ""
    steps: int = Field(default=12, ge=1, le=200)
    start_ticks: int | None = Field(default=None, ge=0)
    end_ticks: int | None = Field(default=None, ge=0)


class DiffSingerBakePitchRequest(StrictRequestModel):
    voicebank_id: str = ""
    steps: int = Field(default=12, ge=1, le=200)
    start_ticks: int | None = Field(default=None, ge=0)
    end_ticks: int | None = Field(default=None, ge=0)
    sample_step_ms: float = Field(default=40.0, ge=15.0, le=250.0)
    recalculate: bool = False


class DiffSingerCatalogInstallRequest(StrictRequestModel):
    item_id: str = Field(min_length=1, max_length=128)
    use_mirror: bool = False
    include_recommended_vocoder: bool = True
    wait: bool = True


class SoundFontInstallRequest(StrictRequestModel):
    item_id: str = Field(min_length=1, max_length=128)
    wait: bool = True


class DiffSingerVoiceMixRequest(StrictRequestModel):
    speaker_mix: dict[str, float] = Field(default_factory=dict)


class DiffSingerPhonemeTimingItem(StrictRequestModel):
    symbol: str = Field(min_length=1)
    start_ms: float = 0.0
    duration_ms: float = Field(ge=5.0)
    is_vowel: bool = False
    locked: bool | None = None


class NotePhonemeTimingsRequest(StrictRequestModel):
    timings: list[DiffSingerPhonemeTimingItem] = Field(min_length=1)
    lock: bool = True


class CreateBusRequest(StrictRequestModel):
    name: str = ""
    color: str = ""


class SplitNoteRequest(StrictRequestModel):
    split_ticks: int


class MergeNotesRequest(StrictRequestModel):
    note_ids: list[str]


class MelismaticNoteRequest(StrictRequestModel):
    start_ticks: int
    duration_ticks: int
    pitch: int


class RippleDeleteRangeRequest(StrictRequestModel):
    start_ticks: int
    end_ticks: int


class PlaceMediaClipRequest(StrictRequestModel):
    media_name: str
    start_ticks: int = Field(default=0, ge=0)
    track_id: str | None = None


class BounceInPlaceRequest(StrictRequestModel):
    clip_id: str | None = None
    destination: Literal["replace", "new_track"] = "replace"


class ConsolidateClipsRequest(StrictRequestModel):
    clip_ids: list[str]


class EffectAddRequest(StrictRequestModel):
    type: str = "eq3"


class ExternalPluginEffectAddRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    plugin_name: str = Field(default="", max_length=256)
    owner: Literal["track", "bus", "master"] = "master"
    owner_id: str = ""


class FxLikeRequest(StrictRequestModel):
    liked: bool


class FxChainSaveRequest(StrictRequestModel):
    name: str
    effects: list[dict[str, Any]]


class FxChainRenameRequest(StrictRequestModel):
    name: str


class ApplyFxChainRequest(StrictRequestModel):
    target: str = "master"


class MasterVolumeRequest(StrictRequestModel):
    volume: float


class AudioClipProcessRequest(StrictRequestModel):
    operation: str
    pitch_semitones: float = 0.0
    formant_semitones: float = 0.0
    tempo_factor: float | None = None


class AudioClipWarpRequest(StrictRequestModel):
    enabled: bool | None = None
    markers: list[dict[str, Any]] | None = None
    reset: bool = False
    sync_project: bool = False
    mode: str | None = None
    set_clip_start: float | None = None
    slide: float | None = None


class VideoTrackConfigRequest(StrictRequestModel):
    visible: bool | None = None
    mute: bool | None = None
    solo: bool | None = None
    volume: float | None = None


class VideoClipPatchRequest(StrictRequestModel):
    start_ticks: float | None = None
    fade_in_ticks: float | None = None
    fade_out_ticks: float | None = None
    gain_db: float | None = None
    label: str | None = None
    scale: float | None = None
    offset_x: float | None = None
    offset_y: float | None = None
    fade_in_ms: int | None = None
    fade_out_ms: int | None = None


class VideoComposerSessionRequest(StrictRequestModel):
    title: str = ""


class VideoComposerGenerateRequest(StrictRequestModel):
    prompt: str
    use_loop: bool = False
    backend: Literal["auto", "acestep", "flash"] = "auto"


class UnisonConfigureRequest(StrictRequestModel):
    enabled: bool | None = None
    offset_ms: float | None = None
    spread: float | None = None


class UnisonVoiceAddRequest(StrictRequestModel):
    voice_id: str
    reference_voice_path: str | None = None
    gain: float = 1.0


class UnisonVoicePatchRequest(StrictRequestModel):
    voice_id: str | None = None
    reference_voice_path: str | None = None
    gain: float | None = None


class UnisonReorderRequest(StrictRequestModel):
    direction: int


class UnisonPresetSaveRequest(StrictRequestModel):
    name: str
    tags: list[str] = []
    language: str = "zh"


class UnisonPresetPatchRequest(StrictRequestModel):
    name: str | None = None
    tags: list[str] | None = None
    language: str | None = None


class UnisonPresetApplyRequest(StrictRequestModel):
    preset_id: str


class InstrumentUnisonPresetSaveRequest(StrictRequestModel):
    name: str
    tags: list[str] = []


class InstrumentUnisonPresetPatchRequest(StrictRequestModel):
    name: str | None = None
    tags: list[str] | None = None


class InstrumentUnisonPresetApplyRequest(StrictRequestModel):
    preset_id: str


class VocalDoublesRequest(StrictRequestModel):
    count: int = 2
    similarity: float = 87.5
    randomize_user_pitch: bool = False
    seed: int | None = None


class HarmonyGenerateRequest(StrictRequestModel):
    mode: str
    delay_ticks: int = 0
    volume: float = 0.65
    scale_root: int = 0
    scale_type: str = "major"
    name: str | None = None


class PronunciationApplyRequest(StrictRequestModel):
    syllable: str


class MidiClipCreateRequest(StrictRequestModel):
    track_id: str
    start_ticks: int = 0
    duration_ticks: int = 0
    name: str = "MIDI Clip"


class MidiClipNotesRequest(StrictRequestModel):
    notes: list[dict[str, Any]] = Field(default_factory=list)


class ChordTrackConfigRequest(StrictRequestModel):
    visible: bool | None = None
    mute: bool | None = None
    volume: float | None = None


class ChordClipCreateRequest(StrictRequestModel):
    start_ticks: int = 0


class ChordEventUpdateRequest(StrictRequestModel):
    root: int | None = None
    quality: str | None = None
    bass_pc: int | None = None


class ChordResizeRequest(StrictRequestModel):
    duration_ticks: int


class ChordLoopRequest(StrictRequestModel):
    loop_count: int


class PhonemeTimingRequest(StrictRequestModel):
    symbols: list[str]
    duration_ms: float



class NoteRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    start_ticks: StrictInt = Field(ge=0)
    duration_ticks: StrictInt = Field(ge=1)
    pitch: StrictInt = Field(ge=0, le=127)
    lyric: str = ""
    velocity: StrictInt = Field(default=90, ge=0, le=127)
    clip_id: str | None = None


class MidiClipControllerCurveRequest(StrictRequestModel):
    points: list[dict[str, Any]]


class RenderRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    track_id: str | None = None
    source_audio: str | None = None
    reference_voice: str | None = None
    caption: str = ""
    lyrics: str = ""
    start_s: float | None = None
    end_s: float | None = None
    clip_id: str | None = None
    pitch_shift: int = 0
    auto_shift: bool = False
    duration_seconds: float | None = None
    arrangement_start_ticks: int | None = None
    music_track_classes: list[str] | None = None
    music_track: str | None = None
    cover_strength: float | None = None
    repaint_strength: float | None = None
    sound_pitch_shift: float = 0.0
    sound_loudness: float = 1.0
    sound_loop_ready: bool = False
    sound_loop_crossfade_ms: float = 0.0
    speech_rows: list[dict] | None = None
    speech_voice: str = "en_US-lessac-medium"
    speech_speed: float = 1.0
    speech_pitch: float = 0.0
    speech_loudness: float = 1.0
    key_override: str = ""
    music_backend: Literal["auto", "acestep", "flash"] = "auto"

    @field_validator("sound_loop_crossfade_ms")
    @classmethod
    def valid_sound_loop_crossfade_ms(cls, value: float) -> float:
        crossfade = float(value)
        if not math.isfinite(crossfade) or crossfade < 0.0:
            raise ValueError("sound_loop_crossfade_ms must be finite and non-negative")
        return crossfade

    @field_validator(
        "start_s",
        "end_s",
        "duration_seconds",
        "cover_strength",
        "repaint_strength",
        "sound_pitch_shift",
        "sound_loudness",
        "speech_speed",
        "speech_pitch",
        "speech_loudness",
    )
    @classmethod
    def valid_finite_request_floats(cls, value: float | None) -> float | None:
        if value is None:
            return None
        num = float(value)
        if not math.isfinite(num):
            raise ValueError("render request numeric fields must be finite")
        return num


class AddLayerCandidatesRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    layer_type: str
    caption: str
    start_s: float
    end_s: float
    use_full_project_context: bool = False
    candidate_count: int = 1
    lyrics: str = ""
    custom_instrument: str = ""


class FlashAbcExportRequest(StrictRequestModel):
    track_id: str | None = None
    include_chords: bool = True
    include_ins: bool = False


class FlashGenerateRequest(StrictRequestModel):
    caption: str
    mode: Literal["score", "prompt"] = "score"
    track_id: str | None = None
    include_chords: bool = True
    include_ins: bool = False
    lyrics: str | None = None
    score: str | None = None
    duration: float | None = Field(default=None, gt=0.08, le=600.0)
    seed: int | None = None
    bpm: float | None = Field(default=None, ge=20.0, le=360.0)
    keyscale: str | None = None
    timesignature: int | None = Field(default=None, ge=1, le=16)
    streaming: bool = True
    use_abc: bool = True


class FlashSessionControlRequest(StrictRequestModel):
    action: Literal["pause", "resume", "stop"]


class FlashRetakeRequest(StrictRequestModel):
    seconds: float | None = Field(default=None, ge=0.0, le=600.0)
    abc_prefix: str | None = None
    seed: int | None = None


class FlashImportRequest(StrictRequestModel):
    track_name: str = ""
    start_ticks: int = Field(default=0, ge=0)
    split_stems: bool = False
    extract_vocal_midi: bool = False


def get_project(project_id: str) -> Project:
    try:
        return store.get(project_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except CorruptProjectError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def validate_project_editing_invariants(project: Project) -> None:
    try:
        validate_project_routing(project)
        validate_frozen_tracks(project)
        for track in project.tracks:
            automation_sources = [track.automation, *((clip.automation) for clip in track.vocal_clips or [])]
            for automation in automation_sources:
                for point in automation.pitch_cents:
                    if point.value < -600 or point.value > 600:
                        raise ValueError("pitch_cents values must be within ±600 cents")
                    if point.absolute_pitch is not None and not 0.0 <= point.absolute_pitch <= 127.0:
                        raise ValueError("pitch_cents absolute_pitch values must be valid MIDI pitches in [0, 127]")
        for track in project.vocal_tracks():
            if track.vocal_clips:
                ordered_clips = sorted(track.vocal_clips, key=lambda c: (c.start_ticks, c.id))
                for prev_clip, next_clip in zip(ordered_clips, ordered_clips[1:], strict=False):
                    if next_clip.start_ticks < prev_clip.start_ticks + prev_clip.duration_ticks:
                        raise ValueError("vocal clips may not overlap on a monophonic vocal track")
                clip_by_id = {clip.id: clip for clip in ordered_clips}
                for note in track.notes:
                    if note.clip_id and note.clip_id in clip_by_id:
                        owner = clip_by_id[note.clip_id]
                        if note.start_ticks < owner.start_ticks or note.end_ticks > owner.end_ticks:
                            expanded_start = min(owner.start_ticks, note.start_ticks)
                            expanded_end = max(owner.end_ticks, note.end_ticks)
                            for other in ordered_clips:
                                if other.id == owner.id:
                                    continue
                                if expanded_start < other.end_ticks and expanded_end > other.start_ticks:
                                    raise ValueError("note extends outside its vocal clip into an adjacent vocal clip")
            flexible = track_allows_flexible_phoneme_timing(track)
            ordered = sorted(track.notes, key=lambda note: (note.start_ticks, note.pitch, note.id))
            for previous, following in zip(ordered, ordered[1:], strict=False):
                if following.start_ticks < previous.start_ticks + previous.duration_ticks:
                    raise ValueError("vocal notes may not overlap on a monophonic track; trim or move the conflicting note")
            ensure_ordered_note_phonemes(
                track.notes,
                lambda note, track=track: effective_note_language(note, track),
                lambda note: project.tick_duration_seconds(note.start_ticks, note.duration_ticks) * 1000.0,
                require_beat_anchor=not flexible,
            )
            if not flexible:
                validate_absolute_beat_anchor(track.notes, project.ppq, project.bpm, project=project)
    except (PhonemeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc



def _render_job_id_for_path(raw_path: str, project_id: str) -> str | None:
    parts = Path(raw_path).parts
    try:
        index = parts.index(project_id)
    except ValueError:
        return None
    if index + 1 < len(parts) and parts[index + 1].startswith("job_"):
        return parts[index + 1]
    return None


def _unacknowledged_render_job(job_id: str | None, awareness_timestamp: float, acknowledged_jobs: set[str] | None = None) -> bool:
    if not job_id:
        return False
    if acknowledged_jobs and job_id in acknowledged_jobs:
        return False
    job = render_service.jobs.get(job_id)
    if job is None or job.status not in {"running", "completed"}:
        return False
    completed_at = job.finished_at
    if completed_at is None and job.status == "running":
        # Project integration happens immediately before final job completion. Treat
        # already-integrated output from that tiny window as fresh rather than losing it.
        completed_at = time.time()
    return bool(completed_at and completed_at > awareness_timestamp)


def merge_unacknowledged_render_outputs(current: Project, incoming: Project) -> Project:
    """Merge job-generated output into a stale whole-project autosave.

    Whole-project saves cannot express intent per object. Render metadata is not
    user-editable, so current output state is always authoritative for a track that
    still exists. Fresh job-created tracks/clips are preserved only when the incoming
    project's last-edit timestamp predates job completion; once the client knew about
    them, deleting them is honored.
    """
    awareness = float(incoming.updated_at or 0)
    acknowledged_jobs = set(incoming.render_job_awareness or {})
    stale_incoming = float(incoming.updated_at or 0) + 1e-6 < float(current.updated_at or 0)
    incoming_tracks = {track.id: track for track in incoming.tracks}
    for current_track in current.tracks:
        incoming_track = incoming_tracks.get(current_track.id)
        if incoming_track is None:
            if _unacknowledged_render_job(current_track.created_by_job_id, awareness, acknowledged_jobs):
                incoming.tracks.append(current_track.model_copy(deep=True))
            elif stale_incoming and not current_track.created_by_job_id:
                incoming.tracks.append(current_track.model_copy(deep=True))
            continue

        track_render_job_id = _render_job_id_for_path(current_track.render_path, current.id) if current_track.render_path else None
        current_track_rev = int(current_track.render_revision or 0)
        incoming_track_rev = int(incoming_track.render_revision or 0)
        track_job_acknowledged = bool(track_render_job_id and track_render_job_id in acknowledged_jobs)
        intentionally_reverted_track_render = bool(
            not stale_incoming
            and (
                (
                    track_job_acknowledged
                    and (
                        (
                            incoming_track.render_path is None
                            and incoming_track_rev == 0
                            and incoming_track.render_fingerprint is None
                        )
                        or incoming_track_rev < current_track_rev
                    )
                )
                or (
                    not _unacknowledged_render_job(track_render_job_id, awareness, acknowledged_jobs)
                    and incoming_track_rev < current_track_rev
                    and (track_render_job_id is None or track_job_acknowledged)
                )
            )
        )
        if not intentionally_reverted_track_render:
            incoming_track.render_path = current_track.render_path
            incoming_track.render_revision = current_track.render_revision
            incoming_track.render_fingerprint = current_track.render_fingerprint
            if current_track.vocal_render_mode:
                incoming_track.vocal_render_mode = current_track.vocal_render_mode

        current_vocal_clips = {clip.id: clip for clip in (current_track.vocal_clips or [])}
        for incoming_vc in incoming_track.vocal_clips or []:
            current_vc = current_vocal_clips.get(incoming_vc.id)
            if current_vc is None:
                continue
            current_rev = int(current_vc.render_revision or 0)
            incoming_rev = int(incoming_vc.render_revision or 0)
            vc_render_job_id = _render_job_id_for_path(current_vc.render_path, current.id) if current_vc.render_path else None
            vc_job_acknowledged = bool(vc_render_job_id and vc_render_job_id in acknowledged_jobs)
            vc_job_unacked = _unacknowledged_render_job(vc_render_job_id, awareness, acknowledged_jobs)
            intentionally_reverted_vc_render = bool(
                not stale_incoming
                and not vc_job_unacked
                and (
                    intentionally_reverted_track_render
                    or vc_job_acknowledged
                    or (vc_render_job_id is None and track_job_acknowledged)
                    or (
                        vc_render_job_id is None
                        and track_render_job_id is None
                        and bool(acknowledged_jobs)
                    )
                )
                and (
                    (incoming_vc.render_path is None and incoming_rev == 0)
                    or incoming_rev < current_rev
                )
            )
            if not intentionally_reverted_vc_render and (
                current_rev >= incoming_rev or (current_vc.render_path and not incoming_vc.render_path)
            ):
                incoming_vc.render_path = current_vc.render_path
                incoming_vc.render_revision = current_vc.render_revision
                incoming_vc.render_fingerprint = current_vc.render_fingerprint
                incoming_vc.render_preroll_seconds = current_vc.render_preroll_seconds

        incoming_clips = {clip.id: clip for clip in incoming_track.clips}
        for current_clip in current_track.clips:
            job_ids = [
                current_clip.created_by_job_id,
                current_clip.updated_by_job_id,
                _render_job_id_for_path(current_clip.path, current.id),
            ]
            if not any(_unacknowledged_render_job(job_id, awareness, acknowledged_jobs) for job_id in job_ids):
                continue
            incoming_clip = incoming_clips.get(current_clip.id)
            if incoming_clip is None:
                if current_clip.created_by_job_id:
                    incoming_track.clips.append(current_clip.model_copy(deep=True))
                continue
            incoming_clip.path = current_clip.path
            # Repaint output is a full-length replacement aligned with the original
            # source file; duration remains a user-controlled trim, not job output.
            incoming_clip.label = current_clip.label
            incoming_clip.created_by_job_id = current_clip.created_by_job_id
            incoming_clip.updated_by_job_id = current_clip.updated_by_job_id
            if current_clip.transcribed_lyrics and not incoming_clip.transcribed_lyrics:
                incoming_clip.transcribed_lyrics = [item.model_copy(deep=True) for item in current_clip.transcribed_lyrics]
        clear_orphaned_media_render_path(incoming_track)
    return incoming

def publish_project(project: Project) -> None:
    event_bus.publish("project_updated", {"project_id": project.id, "project": project.model_dump(mode="json")})


def publish_sound_pool_update(project_id: str, action: str, entry: dict[str, Any] | None = None, entry_id: str = "") -> None:
    event_bus.publish("sound_pool", {
        "project_id": project_id,
        "action": action,
        "entry": entry,
        "entry_id": entry_id or str((entry or {}).get("id") or ""),
    })


def publish_speech_storyboard_update(project_id: str, rows: list[dict[str, Any]]) -> None:
    event_bus.publish("speech_storyboard", {"project_id": project_id, "rows": rows})


def publish_sample_library_update(action: str, sample: dict[str, Any] | None = None, sample_id: str = "") -> None:
    event_bus.publish("sample_library", {
        "action": action,
        "sample": sample,
        "sample_id": sample_id or str((sample or {}).get("id") or ""),
    })


def publish_fx_library_update(action: str, effect_type: str = "", chain: dict[str, Any] | None = None, chain_id: str = "") -> None:
    event_bus.publish("fx_library", {
        "action": action,
        "effect_type": effect_type,
        "chain": chain,
        "chain_id": chain_id or str((chain or {}).get("id") or ""),
    })


def publish_template_library_update(action: str, template: dict[str, Any] | None = None, template_id: str = "") -> None:
    event_bus.publish("template_library", {
        "action": action,
        "template": template,
        "template_id": template_id or str((template or {}).get("id") or ""),
    })


@app.post("/api/internal/project-updated")
def internal_project_updated(payload: dict[str, Any]):
    if not isinstance(payload, dict) or not payload.get("id"):
        raise HTTPException(422, "project id is required")
    try:
        project = Project.model_validate(payload)
    except ValidationError as exc:
        detail = [{"loc": list(err.get("loc", ())), "msg": err.get("msg", "invalid value"), "type": err.get("type", "value_error")} for err in exc.errors(include_url=False)]
        raise HTTPException(422, detail) from exc
    try:
        current = store.get(project.id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(404, f"project not found: {project.id}") from exc
    if float(project.updated_at or 0.0) + 1e-6 < float(current.updated_at or 0.0):
        raise HTTPException(409, "stale project_updated notification rejected")
    publish_project(project)
    return {"ok": True}


@app.post("/api/internal/sound-pool-updated")
def internal_sound_pool_updated(payload: dict[str, Any]):
    project_id = str(payload.get("project_id") or "")
    if not project_id:
        raise HTTPException(400, "project_id is required")
    action = str(payload.get("action") or "updated")
    entry = payload.get("entry") if isinstance(payload.get("entry"), dict) else None
    publish_sound_pool_update(project_id, action, entry, str(payload.get("entry_id") or ""))
    return {"ok": True}


@app.post("/api/internal/template-library-updated")
def internal_template_library_updated(payload: dict[str, Any]):
    template = payload.get("template") if isinstance(payload.get("template"), dict) else None
    publish_template_library_update(str(payload.get("action") or "updated"), template, str(payload.get("template_id") or ""))
    return {"ok": True}


@app.post("/api/internal/fx-library-updated")
def internal_fx_library_updated(payload: dict[str, Any]):
    chain = payload.get("chain") if isinstance(payload.get("chain"), dict) else None
    publish_fx_library_update(
        str(payload.get("action") or "updated"),
        str(payload.get("effect_type") or ""),
        chain,
        str(payload.get("chain_id") or ""),
    )
    return {"ok": True}


@app.post("/api/internal/sample-library-updated")
def internal_sample_library_updated(payload: dict[str, Any]):
    action = str(payload.get("action") or "updated")
    sample = payload.get("sample") if isinstance(payload.get("sample"), dict) else None
    publish_sample_library_update(action, sample, str(payload.get("sample_id") or ""))
    return {"ok": True}


@app.post("/api/internal/speech-storyboard-updated")
def internal_speech_storyboard_updated(payload: dict[str, Any]):
    project_id = str(payload.get("project_id") or "")
    rows = payload.get("rows")
    if not project_id or not isinstance(rows, list):
        raise HTTPException(400, "project_id and rows are required")
    publish_speech_storyboard_update(project_id, rows)
    return {"ok": True}


@app.post("/api/internal/media-updated")
def internal_media_updated(payload: dict[str, Any]):
    action = str(payload.get("action") or "updated")
    media = payload.get("media") or {}
    event_bus.publish("media_library", {"action": action, "media": media})
    return {"ok": True}


@app.post("/api/internal/voice-library-updated")
def internal_voice_library_updated(payload: dict[str, Any]):
    action = str(payload.get("action") or "updated")
    event_bus.publish("voice_library", dict(payload, action=action))
    return {"ok": True}


@app.post("/api/internal/instrument-library-updated")
def internal_instrument_library_updated(payload: dict[str, Any]):
    action = str(payload.get("action") or "updated")
    event_name = "soundfont_library" if payload.get("event") == "soundfont_library" else "instrument_library"
    event_bus.publish(event_name, dict(payload, action=action))
    return {"ok": True}


@app.post("/api/internal/handoff-settings-updated")
def internal_handoff_settings_updated():
    # CLI/MCP processes share the same durable settings file but do not own the
    # server's daemon watcher. This loopback notification lets a running server
    # reconcile watcher lifecycle promptly instead of only after restart.
    handoff_service.sync_watcher_state()
    _publish_handoff_event({"type": "settings_updated", "time": time.time(), "payload": {}})
    return {"ok": True, "status": handoff_service.status()}


@app.post("/api/internal/project-deleted")
def internal_project_deleted(payload: dict[str, Any]):
    project_id = str(payload.get("project_id") or "")
    if not project_id:
        raise HTTPException(400, "project_id is required")
    event_bus.publish("project_deleted", {"project_id": project_id})
    return {"ok": True}


@app.get("/api/health")
def health() -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": True,
        "service": "bdf-studio",
        "fixture_mode": env_get("BDF_STUDIO_CI_SYNTH_FIXTURE") == "1",
        "vram": vram_manager.status(allow_cached=True, probe_timeout_seconds=0.03),
    }
    health_nonce = str(env_get("BDF_STUDIO_HEALTH_NONCE", "") or "").strip()
    if health_nonce:
        payload["health_nonce"] = health_nonce
    return payload


@app.get("/api/system/diagnostics")
def system_diagnostics() -> dict[str, Any]:
    payload = collect_runtime_diagnostics(data_dir=DATA)
    if is_remote_mode():
        return redact_runtime_diagnostics(payload)
    return payload


@app.get("/api/system/soundfonts")
def list_system_soundfonts() -> dict[str, Any]:
    return {
        "fluidsynth": fluidsynth_status(),
        "catalog": render_service.catalog_installer.list_soundfont_catalog(),
    }


@app.post("/api/system/soundfonts/install")
async def install_system_soundfont(request: SoundFontInstallRequest) -> dict[str, Any]:
    try:
        item = render_service.catalog_installer.get_item(request.item_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    if item.category != "gm_soundfont":
        raise HTTPException(422, f"Item {request.item_id} is not a GM SoundFont catalog entry")

    def _run() -> dict[str, Any]:
        result = render_service.catalog_installer.install_item(request.item_id)
        event_bus.publish("soundfont_library", {"action": "installed", "item_id": request.item_id})
        return {**result, "fluidsynth": fluidsynth_status()}

    if not request.wait:
        threading.Thread(target=lambda: _safe_bg_catalog(_run), daemon=True).start()
        return {"started": True, "item_id": request.item_id}
    try:
        return await asyncio.to_thread(_run)
    except RuntimeError as exc:
        sanitized = redact_log_text(_redact_string_paths(str(exc)))
        raise HTTPException(409, sanitized) from exc
    except ValueError as exc:
        sanitized = redact_log_text(_redact_string_paths(str(exc)))
        raise HTTPException(422, sanitized) from exc
    except Exception as exc:
        sanitized = redact_log_text(_redact_string_paths(str(exc)))
        raise HTTPException(422, f"SoundFont installation failed: {sanitized}") from exc


def _soulx_worker_status_payload() -> dict[str, Any]:
    engine = getattr(render_service, "vocal_engine", None)
    if engine is not None and hasattr(engine, "worker_status"):
        payload = dict(engine.worker_status())
        return _redact_value(payload) if is_remote_mode() else payload
    return {
        "alive": False,
        "enabled": False,
        "pid": None,
        "mode": None,
        "model_path": None,
        "renders_completed": 0,
        "warm_hits": 0,
        "idle_timeout_s": 0.0,
        "last_used_at": None,
        "device": "fixture",
    }


@app.get("/api/system/soulx-worker")
def system_soulx_worker_status() -> dict[str, Any]:
    return _soulx_worker_status_payload()


def _acestep_worker_status_payload() -> dict[str, Any]:
    engine = getattr(render_service, "music_engine", None)
    if engine is not None and hasattr(engine, "worker_status"):
        payload = dict(engine.worker_status())
        return _redact_value(payload) if is_remote_mode() else payload
    return {
        "alive": False,
        "enabled": False,
        "pid": None,
        "model_config": None,
        "renders_completed": 0,
        "warm_hits": 0,
        "idle_timeout_s": 0.0,
        "last_used_at": None,
        "device": "fixture",
    }


@app.get("/api/system/acestep-worker")
def system_acestep_worker_status() -> dict[str, Any]:
    return _acestep_worker_status_payload()


@app.post("/api/system/acestep-worker/unload")
def system_acestep_worker_unload() -> dict[str, Any]:
    engine = getattr(render_service, "music_engine", None)
    unloaded = False
    if engine is not None and hasattr(engine, "unload_worker"):
        unloaded = bool(engine.unload_worker())
    evicted = vram_manager.evict_all()
    return {
        "unloaded": bool(unloaded or evicted),
        "status": _acestep_worker_status_payload(),
    }


@app.post("/api/system/soulx-worker/unload")
def system_soulx_worker_unload() -> dict[str, Any]:
    engine = getattr(render_service, "vocal_engine", None)
    unloaded = False
    if engine is not None and hasattr(engine, "unload_worker"):
        unloaded = bool(engine.unload_worker())
    evicted = vram_manager.evict_all()
    # SVC post-processing can cache a CUDA-backed faster-whisper model in the
    # server process. Explicit memory unloading must drop that auxiliary cache
    # too; otherwise the worker is gone while most of its apparent VRAM remains.
    release_cached_transcription_models()
    return {
        "unloaded": bool(unloaded or evicted),
        "status": _soulx_worker_status_payload(),
    }


@app.get("/api/system/engine-env")
def system_engine_env_status() -> dict[str, Any]:
    from bdf_studio.core.engine_env import engine_env_summary

    summary = engine_env_summary(data_dir=DATA)
    if is_remote_mode():
        for field in (
            "ai_root",
            "default_ai_root",
            "previous_ai_root",
            "env_dir",
            "external_dir",
            "cache_dir",
            "python_executable",
        ):
            if summary.get(field):
                summary[field] = "[redacted]"
    return summary


@app.put("/api/system/engine-env")
def system_engine_env_update(request: SystemEngineEnvUpdateRequest) -> dict[str, Any]:
    from bdf_studio.core.engine_env import (
        engine_env_summary,
        is_bundled_runtime,
        update_ai_root_setting,
    )

    if is_remote_mode():
        raise HTTPException(
            403,
            "changing local engine storage directory is disabled in remote mode",
        )
    if not is_bundled_runtime():
        raise HTTPException(
            409,
            "custom AI directory setting is only available in packaged desktop mode",
        )
    if bootstrap_manager.is_running():
        raise HTTPException(
            409,
            "cannot change engine storage directory while an installation is in progress",
        )
    try:
        update_ai_root_setting(
            request.ai_root,
            data_dir=DATA,
            reset=bool(request.reset),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(422, f"unable to update engine directory: {exc}") from exc
    _refresh_engines_after_env_change()
    return engine_env_summary(data_dir=DATA, force_probe=True)


@app.get("/api/system/install/status")
def system_install_status() -> dict[str, Any]:
    return bootstrap_manager.status_dict()


@app.post("/api/system/install/start")
def system_install_start(request: SystemInstallStartRequest) -> dict[str, Any]:
    if is_remote_mode() and str(env_get("BDF_STUDIO_ALLOW_REMOTE_INSTALL", "") or "").strip().lower() not in {
        "1", "true", "yes",
    }:
        raise HTTPException(
            403,
            "in-app dependency installation is disabled in remote mode; set BDF_STUDIO_ALLOW_REMOTE_INSTALL=1 on the host to allow",
        )
    try:
        return bootstrap_manager.start(
            profile=request.profile,
            use_china_mirror=request.use_china_mirror,
            install_deps=request.install_deps,
            hf_endpoint=request.hf_endpoint,
            pypi_mirror=request.pypi_mirror,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/system/install/cancel")
def system_install_cancel() -> dict[str, Any]:
    return bootstrap_manager.cancel()


@app.get("/api/system/log")
def system_runtime_log() -> dict[str, Any]:
    payload = read_log_tail(desktop_log_path(DATA))
    if is_remote_mode():
        payload["path"] = Path(str(payload.get("path") or "bdf-studio.log")).name
    return payload


@app.post("/api/system/log/open-directory")
def system_open_log_directory() -> dict[str, Any]:
    if is_remote_mode():
        raise HTTPException(403, "opening host directories is disabled in remote mode")
    log_dir = desktop_log_path(DATA).parent
    try:
        open_directory_in_file_manager(log_dir)
    except Exception as exc:
        sanitized = redact_log_text(_redact_string_paths(str(exc)))
        raise HTTPException(503, f"unable to open log directory: {sanitized}") from exc
    return {"ok": True, "path": str(log_dir)}


DESKTOP_FILE_TOKEN_HEADER = "x-bdf-studio-desktop-token"
PROJECT_AUDIO_IMPORT_SUFFIXES = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".aiff", ".aif", ".ape"}
DESKTOP_EXPORT_SUFFIXES = {
    "wav": {".wav"},
    "mp3": {".mp3"},
    "flac": {".flac"},
    "ogg": {".ogg"},
    "stems": {".zip"},
    "mp4": {".mp4"},
    "video": {".mp4", ".mov", ".webm"},
    "mid": {".mid"},
    "lrc": {".lrc"},
    "abc": {".abc"},
    "ustx": {".ustx"},
    "ufdata": {".ufdata"},
    "svp": {".svp"},
    "vpr": {".vpr"},
}


class _TauriDesktopFileManager:
    """Adapter authorizing desktop file endpoints when running inside Tauri v2 shell."""

    def __init__(self, security_token: str) -> None:
        self.security_token = security_token

    def capabilities(self) -> dict[str, Any]:
        return {
            "desktop_mode": True,
            "backend": "tauri",
            "supports_subwindows": True,
            "frameless": True,
            "window_chrome": "frameless",
            "native_file_dialogs": True,
            "dirty_close_guard": True,
            "open_windows": [],
            "available_kinds": ["mixer", "video", "setup", "jobs"],
        }

    def open_file_dialog(self, _options: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"ok": False, "error": "use Tauri IPC file dialog"}

    def open_folder_dialog(self, _options: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"ok": False, "error": "use Tauri IPC folder dialog"}

    def save_file_dialog(self, _options: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"ok": False, "error": "use Tauri IPC save dialog"}

    def reveal_path(self, path: str) -> dict[str, Any]:
        try:
            target = Path(str(path or "")).expanduser()
            directory = target if target.is_dir() else target.parent
            open_directory_in_file_manager(directory)
            return {"ok": True, "path": str(target), "mode": "folder"}
        except Exception as exc:
            return {"ok": False, "path": str(path or ""), "error": str(exc)}

    def resolve_close_request(self, action: str) -> dict[str, Any]:
        normalized = str(action or "").strip().lower()
        if normalized == "cancel":
            return {"ok": True, "cancelled": True}
        if normalized in {"close", "exit", "exit_without_saving", "discard"}:
            return {"ok": True, "closed": True}
        return {"ok": False, "error": f"unsupported close action: {action!r}"}


def _desktop_file_manager(request: Request) -> Any:
    if _desktop_window_manager is not None:
        manager = _desktop_window_manager
    elif env_get("BDF_STUDIO_DESKTOP_SHELL", "").strip().lower() == "tauri":
        tauri_token = str(env_get("BDF_STUDIO_DESKTOP_TOKEN", "") or "").strip()
        if not tauri_token:
            raise HTTPException(503, "desktop file-access token is unavailable")
        manager = _TauriDesktopFileManager(tauri_token)
    else:
        raise HTTPException(503, "desktop WebView mode is not active")
    token = getattr(manager, "security_token", None)
    if not token:
        raise HTTPException(503, "desktop file-access token is unavailable")
    supplied = request.headers.get(DESKTOP_FILE_TOKEN_HEADER, "")
    if not hmac.compare_digest(supplied, str(token)):
        raise HTTPException(403, "missing or invalid desktop file-access token")
    return manager


class UpdatePreferencesRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    auto_check: bool | None = None
    ignored_version: str | None = None
    clear_ignored_version: bool = False


class UpdateDownloadRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    use_china_mirror: bool = False


class UpdatePrepareInstallRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    reopen_project_id: str | None = None


@app.get("/api/system/update-check")
def system_update_check_status() -> dict[str, Any]:
    snap = update_checker.status()
    if is_remote_mode():
        snap["cache_dir"] = None
    return snap


@app.post("/api/system/update-check")
def system_update_check_start(
    force: bool = False,
    auto: bool = False,
    use_china_mirror: bool = False,
) -> dict[str, Any]:
    if is_remote_mode():
        raise HTTPException(403, "update checks are disabled in remote mode")
    if not auto and not use_china_mirror:
        return update_checker.start(force=force)
    return update_checker.start(force=force, auto=auto, use_china_mirror=use_china_mirror)


@app.put("/api/system/update/preferences")
def system_update_preferences(payload: UpdatePreferencesRequest) -> dict[str, Any]:
    if is_remote_mode():
        raise HTTPException(403, "update preferences are disabled in remote mode")
    kwargs: dict[str, Any] = {}
    if payload.auto_check is not None:
        kwargs["auto_check"] = payload.auto_check
    if payload.clear_ignored_version:
        kwargs["ignored_version"] = None
    elif payload.ignored_version is not None:
        kwargs["ignored_version"] = payload.ignored_version
    return update_checker.update_preferences(**kwargs)


@app.post("/api/system/update/download")
def system_update_download_start(payload: UpdateDownloadRequest | None = None) -> dict[str, Any]:
    if is_remote_mode():
        raise HTTPException(403, "in-app update download is disabled in remote mode")
    use_mirror = bool(payload.use_china_mirror) if payload is not None else False
    try:
        return update_checker.start_download(use_china_mirror=use_mirror)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/system/update/download/pause")
def system_update_download_pause() -> dict[str, Any]:
    if is_remote_mode():
        raise HTTPException(403, "in-app update download is disabled in remote mode")
    return update_checker.pause_download()


@app.post("/api/system/update/download/cancel")
def system_update_download_cancel() -> dict[str, Any]:
    if is_remote_mode():
        raise HTTPException(403, "in-app update download is disabled in remote mode")
    return update_checker.cancel_download()


@app.get("/api/system/update/reopen-project")
def system_update_reopen_project() -> dict[str, Any]:
    if is_remote_mode():
        raise HTTPException(403, "reopen project state is disabled in remote mode")
    return {"project_id": update_checker.consume_pending_reopen_project()}


@app.post("/api/system/update/prepare-install")
def system_update_prepare_install(payload: UpdatePrepareInstallRequest | None = None) -> dict[str, Any]:
    if is_remote_mode():
        raise HTTPException(403, "in-app installer launch is disabled in remote mode")
    pid = payload.reopen_project_id if payload is not None else None
    try:
        return update_checker.prepare_install(reopen_project_id=pid)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


class PluginScanRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    paths: list[str] = Field(default_factory=list, max_length=12)


@app.get("/api/plugins/capabilities")
def external_plugin_capabilities() -> dict[str, Any]:
    """Report optional native plug-in host availability without importing it eagerly."""
    return plugin_capabilities()


@app.post("/api/plugins/scan")
def scan_external_plugins(request: PluginScanRequest) -> dict[str, Any]:
    """Scan validated user/default plug-in directories with isolated per-candidate inspection."""
    _require_local_or_remote_plugins_allowed()
    try:
        return scan_plugin_directories(request.paths or None)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/desktop/capabilities")
def desktop_capabilities() -> dict[str, Any]:
    if _desktop_window_manager is not None:
        return _desktop_window_manager.capabilities()
    if env_get("BDF_STUDIO_DESKTOP_SHELL", "").strip().lower() == "tauri":
        return {
            "desktop_mode": True,
            "backend": "tauri",
            "supports_subwindows": True,
            "frameless": True,
            "window_chrome": "frameless",
            "open_windows": [],
            "available_kinds": ["mixer", "video", "setup", "jobs"],
        }
    return {
        "desktop_mode": False,
        "backend": "browser",
        "supports_subwindows": False,
        "frameless": False,
        "window_chrome": "browser",
        "open_windows": [],
        "available_kinds": ["mixer", "video", "setup", "jobs"],
    }


@app.post("/api/desktop/windows/open")
def desktop_open_window(request: DesktopWindowOpenRequest) -> dict[str, Any]:
    if _desktop_window_manager is None:
        raise HTTPException(503, "desktop WebView mode is not active")
    try:
        return _desktop_window_manager.open_window(request.kind, project_id=request.project_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/desktop/windows/close")
def desktop_close_window(request: DesktopWindowCloseRequest) -> dict[str, Any]:
    if _desktop_window_manager is None:
        raise HTTPException(503, "desktop WebView mode is not active")
    return _desktop_window_manager.close_window(request.kind)


@app.post("/api/desktop/windows/project")
def desktop_update_window_project(request: DesktopWindowProjectRequest) -> dict[str, Any]:
    if _desktop_window_manager is None:
        raise HTTPException(503, "desktop WebView mode is not active")
    try:
        return _desktop_window_manager.record_window_project(request.kind, request.project_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/desktop/title")
def desktop_set_title(request: DesktopTitleRequest) -> dict[str, Any]:
    if _desktop_window_manager is None:
        raise HTTPException(503, "desktop WebView mode is not active")
    return _desktop_window_manager.set_title(request.title)


@app.post("/api/desktop/files/open")
def desktop_open_file_dialog(payload: DesktopFileDialogRequest, request: Request) -> dict[str, Any]:
    manager = _desktop_file_manager(request)
    return manager.open_file_dialog(payload.model_dump())


@app.post("/api/desktop/files/open-folder")
def desktop_open_folder_dialog(payload: DesktopFileDialogRequest, request: Request) -> dict[str, Any]:
    manager = _desktop_file_manager(request)
    return manager.open_folder_dialog(payload.model_dump())


@app.post("/api/desktop/files/save")
def desktop_save_file_dialog(payload: DesktopFileDialogRequest, request: Request) -> dict[str, Any]:
    manager = _desktop_file_manager(request)
    return manager.save_file_dialog(payload.model_dump())


@app.post("/api/desktop/files/reveal")
def desktop_reveal_path(payload: DesktopRevealRequest, request: Request) -> dict[str, Any]:
    manager = _desktop_file_manager(request)
    result = manager.reveal_path(payload.path)
    if not result.get("ok"):
        raise HTTPException(422, str(result.get("error") or "unable to reveal path"))
    return result


@app.post("/api/desktop/close/resolve")
def desktop_resolve_close(payload: DesktopCloseResolveRequest, request: Request) -> dict[str, Any]:
    manager = _desktop_file_manager(request)
    result = manager.resolve_close_request(payload.action)
    if not result.get("ok"):
        raise HTTPException(422, str(result.get("error") or "unable to resolve close request"))
    return result


_USTX_PACKAGE_ALLOWED_EXTENSIONS = frozenset({
    ".ustx",
    ".ust",
    ".wav",
    ".flac",
    ".ogg",
    ".mp3",
    ".m4a",
    ".aif",
    ".aiff",
    ".mid",
    ".midi",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".lrc",
    ".ass",
    ".srt",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
})


def _extract_ustx_package_source(source_path: Path, package_dir: Path) -> Path:
    """Safely unpack a USTX zip package and return its single project document."""
    package_dir.mkdir(parents=True, exist_ok=False)
    try:
        package_root = package_dir.resolve()
        with zipfile.ZipFile(source_path) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_USTX_PACKAGE_MEMBERS:
                raise HTTPException(
                    422,
                    f"USTX package contains too many members (limit {MAX_USTX_PACKAGE_MEMBERS})",
                )
            declared_total = 0
            actual_total = 0
            seen_names: set[str] = set()
            for member in infos:
                raw_name = member.filename.replace("\\", "/")
                posix_name = PurePosixPath(raw_name)
                if (
                    not raw_name
                    or raw_name.startswith("/")
                    or posix_name.is_absolute()
                    or ".." in posix_name.parts
                    or (posix_name.parts and ":" in posix_name.parts[0])
                ):
                    raise HTTPException(422, f"unsafe USTX package path: {member.filename}")
                mode = (member.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise HTTPException(422, f"unsafe USTX package symlink: {member.filename}")
                if member.is_dir():
                    continue
                if mode not in {0, 0o100000}:
                    raise HTTPException(422, f"unsafe USTX package member type: {member.filename}")
                if int(member.file_size) < 0:
                    raise HTTPException(422, f"invalid USTX package member size: {member.filename}")
                declared_total += int(member.file_size)
                if declared_total > MAX_USTX_PACKAGE_UNCOMPRESSED_BYTES:
                    raise HTTPException(413, "USTX package uncompressed size exceeds safety limit")
                if any(part.lower().endswith((".vst3", ".component", ".lv2")) for part in posix_name.parts):
                    raise HTTPException(422, f"disallowed native plug-in bundle in USTX package: {member.filename}")
                member_suffix = posix_name.suffix.lower()
                if member_suffix not in _USTX_PACKAGE_ALLOWED_EXTENSIONS:
                    raise HTTPException(422, f"unsupported file type in USTX package: {member.filename}")
                lowered_name = raw_name.lower()
                if lowered_name in seen_names:
                    raise HTTPException(422, f"duplicate USTX package member: {member.filename}")
                seen_names.add(lowered_name)
                target = (package_dir / Path(*posix_name.parts)).resolve()
                if not target.is_relative_to(package_root):
                    raise HTTPException(422, f"unsafe USTX package path: {member.filename}")
                current = package_dir
                for part in posix_name.parts[:-1]:
                    current = current / part
                    if current.is_symlink():
                        raise HTTPException(422, f"unsafe USTX package symlink: {member.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                member_written = 0
                with archive.open(member) as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(256 * 1024)
                        if not chunk:
                            break
                        member_written += len(chunk)
                        actual_total += len(chunk)
                        if actual_total > MAX_USTX_PACKAGE_UNCOMPRESSED_BYTES:
                            raise HTTPException(413, "USTX package uncompressed size exceeds safety limit")
                        if member_written > int(member.file_size):
                            raise HTTPException(422, f"USTX package member exceeds declared size: {member.filename}")
                        dst.write(chunk)
        candidates = sorted(package_dir.rglob("*.ustx"))
        if len(candidates) != 1:
            raise HTTPException(422, f"USTX package must contain exactly one .ustx file, found {len(candidates)}")
        return candidates[0]
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, zlib.error, RuntimeError, NotImplementedError) as exc:
        shutil.rmtree(package_dir, ignore_errors=True)
        raise HTTPException(422, f"invalid or corrupted USTX package: {exc}") from exc
    except Exception:
        shutil.rmtree(package_dir, ignore_errors=True)
        raise


def _import_ustx_project_from_source(source_path: Path) -> tuple[Project, Path | None]:
    resolved_source = source_path
    package_dir: Path | None = None
    if source_path.suffix.lower() == ".zip":
        package_dir = UPLOADS / "ustx_packages" / f"pkg_{new_id('ustx')}"
        resolved_source = _extract_ustx_package_source(source_path, package_dir)
    try:
        return import_ustx(
            resolved_source,
            allowed_wave_root=package_dir,
            allow_external_waves=(package_dir is None),
        ), package_dir
    except Exception:
        if package_dir is not None:
            shutil.rmtree(package_dir, ignore_errors=True)
        raise


@app.post("/api/desktop/import/project")
async def desktop_import_project(payload: DesktopProjectImportRequest, request: Request) -> dict[str, Any]:
    _desktop_file_manager(request)
    kind = payload.kind.strip().lower()
    lower_path = payload.path.strip().lower()
    suffix = Path(payload.path).suffix.lower()
    package_dir: Path | None = None

    def _run_desktop_import() -> Project:
        nonlocal package_dir
        valid_explicit_kinds = {
            "audio",
            "bdfproj",
            "bdf_json",
            "midi",
            "mid",
            "musicxml",
            "xml",
            "mxl",
            "ufdata",
            "ustx",
            "project",
            "svp",
        }
        if kind and kind != "auto" and kind not in valid_explicit_kinds:
            raise HTTPException(422, f"unsupported desktop project import kind: {payload.kind}")
        if kind == "audio":
            source = validate_readable_file(payload.path, PROJECT_AUDIO_IMPORT_SUFFIXES, label="audio import")
            loaded = project_from_audio(source, source.stem)
        elif kind in {"bdfproj", "bdf_json"} or (kind in {"", "auto", "project"} and lower_path.endswith((".bdfproj", ".bdf.json"))):
            source = validate_readable_file(payload.path, {".bdfproj", ".json"}, label="BDF Studio project import")
            loaded = Project.load(source)
            if store.path_for(loaded.id).exists():
                loaded.id = new_id("proj")
        elif kind in {"midi", "mid"} or (kind in {"", "auto"} and suffix in {".mid", ".midi"}):
            source = validate_readable_file(payload.path, {".mid", ".midi"}, label="MIDI import")
            loaded = _import_midi_safe(source, title=source.stem, general_midi=payload.general_midi)
        elif kind in {"musicxml", "xml", "mxl"} or (kind in {"", "auto"} and suffix in {".musicxml", ".xml", ".mxl"}):
            source = validate_readable_file(payload.path, {".musicxml", ".xml", ".mxl"}, label="MusicXML import")
            loaded = import_musicxml(source, title=source.stem, mode=payload.musicxml_mode, lyric_verse=payload.lyric_verse or None)
        elif kind == "ufdata" or (kind in {"", "auto"} and suffix == ".ufdata"):
            source = validate_readable_file(payload.path, {".ufdata"}, label="UFDATA import")
            loaded = import_ufdata(source)
        elif kind in {"ustx", "project"} or (kind in {"", "auto"} and suffix in {".ustx", ".zip"}):
            source = validate_readable_file(payload.path, {".ustx", ".zip"}, label="USTX import")
            loaded, package_dir = _import_ustx_project_from_source(source)
        elif kind == "svp" or (kind in {"", "auto"} and suffix == ".svp"):
            source = validate_readable_file(payload.path, {".svp"}, label="SVP import")
            loaded = import_svp(source, title=source.stem)
        else:
            raise HTTPException(422, f"unsupported desktop project import kind: {payload.kind}")
        validate_project_editing_invariants(loaded)
        try:
            store.save(loaded)
        except OSError as exc:
            _reraise_if_storage_os_error(exc)
            raise
        return loaded

    try:
        project = await asyncio.to_thread(_run_desktop_import)
    except HTTPException:
        if package_dir is not None:
            shutil.rmtree(package_dir, ignore_errors=True)
        raise
    except (EOFError, KeyError, OSError, RuntimeError, TypeError, ValueError, zipfile.BadZipFile) as exc:
        if package_dir is not None:
            shutil.rmtree(package_dir, ignore_errors=True)
        raise HTTPException(422, str(exc) or "invalid project import file") from exc
    except Exception:
        if package_dir is not None:
            shutil.rmtree(package_dir, ignore_errors=True)
        raise
    publish_project(project)
    return project.model_dump(mode="json")


@app.post("/api/desktop/import/audio-clip")
def desktop_import_audio_clip(payload: DesktopAudioClipImportRequest, request: Request) -> dict[str, Any]:
    _desktop_file_manager(request)
    get_project(payload.project_id)
    destination: Path | None = None
    try:
        source = validate_readable_file(payload.path, label="audio clip import")
        safe = validate_audio_import_filename(source.name)
        destination = UPLOADS / f"{new_id('clip')}_{safe}"
        shutil.copyfile(source, destination)
        try:
            info = probe_audio_file(destination)
        except ValueError as exc:
            destination.unlink(missing_ok=True)
            destination = None
            raise HTTPException(422, str(exc)) from exc
        with store_project_mutation_lock(store, payload.project_id):
            project = get_project(payload.project_id)
            if payload.track_id:
                try:
                    track = project.track(payload.track_id)
                except KeyError as exc:
                    raise HTTPException(404, str(exc)) from exc
                if track.type not in {TrackType.AUDIO, TrackType.ACCOMPANIMENT}:
                    raise HTTPException(422, "imported audio clips can only be placed on audio/accompaniment tracks; select an audio/accompaniment track or omit track_id")
            else:
                track = project.add_track(Track(name=f"Audio — {Path(safe).stem}", type=TrackType.AUDIO, color="#ff8f5a"))
            duration_ticks = project.seconds_to_ticks_from(max(0, payload.start_ticks), float(info["duration_seconds"]))
            clip = AudioClip(path=str(destination), start_ticks=max(0, payload.start_ticks), duration_ticks=duration_ticks, label=Path(safe).stem)
            auto_analyze_long_clip_tempo(project, clip)
            track.clips.append(clip)
            track.clips.sort(key=lambda item: item.start_ticks)
            store.save(project)
    except HTTPException:
        if destination is not None:
            destination.unlink(missing_ok=True)
        raise
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        if destination is not None:
            destination.unlink(missing_ok=True)
        raise HTTPException(422, str(exc)) from exc
    publish_project(project)
    publish_media_library("created", media_entry(destination))
    return {"project": project.model_dump(mode="json"), "track": track.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.post("/api/desktop/import/audio-files")
def desktop_import_audio_files(payload: DesktopAudioFilesImportRequest, request: Request) -> dict[str, Any]:
    _desktop_file_manager(request)
    get_project(payload.project_id)
    if not payload.paths:
        raise HTTPException(400, "audio file import requires at least one audio file")
    copied: list[tuple[Path, str]] = []
    try:
        sources = [(validate_readable_file(path, label="audio import"), Path(path).name) for path in payload.paths]
        copied = copy_audio_imports_to_uploads(sources, UPLOADS)
        with store_project_mutation_lock(store, payload.project_id):
            project = get_project(payload.project_id)
            result = place_imported_audio_file_batch(project, copied, payload.track_id or None, payload.start_ticks)
            store.save(project)
    except KeyError as exc:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise HTTPException(404, str(exc)) from exc
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise HTTPException(422, str(exc)) from exc
    publish_project(project)
    for destination, _ in copied:
        publish_media_library("created", media_entry(destination))
    return {
        "project": project.model_dump(mode="json"),
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "file_results": result["file_results"],
        "files_imported": result["files_imported"],
    }


@app.post("/api/desktop/import/midi-clips")
def desktop_import_midi_clips(payload: DesktopMidiClipImportRequest, request: Request) -> dict[str, Any]:
    _desktop_file_manager(request)
    get_project(payload.project_id)
    try:
        source = validate_readable_file(payload.path, {".mid", ".midi"}, label="MIDI clip import")
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    imported = _import_midi_safe(source, title=source.stem, general_midi=True)
    with store_project_mutation_lock(store, payload.project_id):
        project = get_project(payload.project_id)
        try:
            result = place_imported_midi_project(project, imported, payload.track_id or None, payload.start_ticks)
        except (KeyError, TypeError, ValueError) as exc:
            raise _midi_clip_error(exc) from exc
        store.save(project)
    publish_project(project)
    return {
        "project": project.model_dump(mode="json"),
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    }


@app.post("/api/desktop/import/video")
def desktop_import_video(payload: DesktopVideoImportRequest, request: Request) -> dict[str, Any]:
    _desktop_file_manager(request)
    get_project(payload.project_id)
    try:
        source = validate_readable_file(payload.path, VIDEO_SUFFIXES, label="video import")
    except (OSError, ValueError) as exc:
        raise _video_error(exc) from exc
    with store_project_mutation_lock(store, payload.project_id):
        project = get_project(payload.project_id)
        try:
            if payload.replace:
                clip = replace_video_clip(project, source, UPLOADS, source.stem, move_source=False)
            else:
                clip = import_video_clip(project, source, UPLOADS, payload.start_ticks, source.stem, move_source=False)
        except Exception as exc:
            raise _video_error(exc) from exc
        store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


def _mirror_export_to_handoff(project_id: str, fmt: str, path: Path) -> None:
    if fmt not in {"wav", "stems"}:
        return
    try:
        project = get_project(project_id)
        handoff_service.mirror_export_file(project, path, fmt)
    except Exception as exc:
        handoff_service.record_error("mirror_export", exc)


@app.post("/api/desktop/export")
def desktop_export_project(payload: DesktopExportRequest, request: Request) -> dict[str, Any]:
    _desktop_file_manager(request)
    try:
        target = validate_export_target(payload.target_path)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    allowed_suffixes = DESKTOP_EXPORT_SUFFIXES.get(payload.fmt)
    if payload.fmt == "video" and payload.file_type.lower() in {"mp4", "mov", "webm"}:
        allowed_suffixes = {f".{payload.file_type.lower()}"}
    if allowed_suffixes is not None and target.suffix.lower() not in allowed_suffixes:
        allowed = ", ".join(sorted(allowed_suffixes))
        raise HTTPException(422, f"desktop {payload.fmt} export target type must be one of: {allowed}")
    source = _write_project_export(
        payload.project_id,
        payload.fmt,
        start_ticks=payload.start_ticks,
        end_ticks=payload.end_ticks,
        range_mode=payload.range_mode,
        file_type=payload.file_type,
        video_codec=payload.video_codec,
        audio_codec=payload.audio_codec,
        width=payload.width,
        height=payload.height,
        frame_rate=payload.frame_rate,
        video_bitrate=payload.video_bitrate,
        audio_bitrate=payload.audio_bitrate,
        use_source_codecs=payload.use_source_codecs,
        include_lyrics=payload.include_lyrics,
        include_phonemes=payload.include_phonemes,
        merge_tracks=payload.merge_tracks,
        track_ids=payload.track_ids,
    )
    try:
        copied = copy_file_atomic(source, target)
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    _mirror_export_to_handoff(payload.project_id, payload.fmt, copied)
    return {
        "ok": True,
        "path": str(copied),
        "file_name": copied.name,
        "size": copied.stat().st_size,
    }


def _handoff_http_error(exc: Exception):
    if isinstance(exc, HTTPException):
        return exc
    return HTTPException(422, redact_log_text(_redact_string_paths(str(exc))))


def _sanitize_handoff_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if not is_remote_mode():
        return payload
    return _redact_value(payload)


@app.get("/api/handoff/status")
def handoff_status() -> dict[str, Any]:
    return handoff_service.status()


def _require_handoff_root_allowed(target_dir: Path | str | None) -> None:
    if not target_dir:
        return
    if is_remote_mode() and str(env_get("BDF_STUDIO_HANDOFF_ALLOW_EXTERNAL", "") or "").strip().lower() not in {
        "1", "true", "yes",
    }:
        try:
            resolved_target = Path(str(target_dir)).expanduser().resolve(strict=False)
            if not resolved_target.is_relative_to(DATA.resolve()):
                raise HTTPException(422, "remote mode restricts handoff directory to inside BDF_STUDIO_DATA_DIR")
        except HTTPException:
            raise
        except (OSError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc


@app.put("/api/handoff/settings")
def update_handoff_settings(payload: HandoffSettingsRequest) -> dict[str, Any]:
    patch = {key: value for key, value in payload.model_dump().items() if value is not None}
    target_dir = patch.get("directory")
    if target_dir is None and patch.get("enabled"):
        existing = handoff_service.settings().get("directory")
        target_dir = str(existing).strip() if existing else None
    _require_handoff_root_allowed(target_dir)
    try:
        settings = handoff_service.update_settings(patch)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _publish_handoff_event({"type": "settings_updated", "time": time.time(), "payload": {}})
    return {"ok": True, "settings": settings, "status": handoff_service.status()}


@app.post("/api/handoff/scan")
def scan_handoff_hotfolder() -> dict[str, Any]:
    try:
        _require_handoff_root_allowed(handoff_service.configured_directory())
        detected = handoff_service.scan_once(strict=True)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True, "detected": detected, "status": handoff_service.status()}


@app.post("/api/handoff/package")
def create_handoff_package(payload: HandoffProjectRequest) -> dict[str, Any]:
    try:
        root = handoff_service.configured_directory()
        if root is None:
            raise ValueError("configure and enable a handoff directory first")
        _require_handoff_root_allowed(root)
        return _sanitize_handoff_payload(export_handoff_package(get_project(payload.project_id), root))
    except Exception as exc:
        raise _handoff_http_error(exc) from exc


@app.post("/api/handoff/stems")
def create_handoff_stems(payload: HandoffProjectRequest) -> dict[str, Any]:
    try:
        root = handoff_service.configured_directory()
        if root is None:
            raise ValueError("configure and enable a handoff directory first")
        _require_handoff_root_allowed(root)
        return _sanitize_handoff_payload(prepare_stems_handoff(get_project(payload.project_id), root))
    except Exception as exc:
        raise _handoff_http_error(exc) from exc


@app.post("/api/handoff/rendered-vocal")
def create_handoff_rendered_vocal(payload: HandoffRenderedVocalRequest) -> dict[str, Any]:
    try:
        root = handoff_service.configured_directory()
        if root is None:
            raise ValueError("configure and enable a handoff directory first")
        _require_handoff_root_allowed(root)
        return _sanitize_handoff_payload(prepare_rendered_vocal_track(get_project(payload.project_id), payload.track_id, root))
    except Exception as exc:
        raise _handoff_http_error(exc) from exc


@app.post("/api/handoff/clip")
def create_handoff_clip(payload: HandoffClipRequest) -> dict[str, Any]:
    try:
        root = handoff_service.configured_directory()
        if root is None:
            raise ValueError("configure and enable a handoff directory first")
        _require_handoff_root_allowed(root)
        return _sanitize_handoff_payload(prepare_clip_handoff(get_project(payload.project_id), payload.track_id, payload.kind, payload.clip_id, root))
    except Exception as exc:
        raise _handoff_http_error(exc) from exc


@app.get("/api/handoff/file")
def download_handoff_file(path: str):
    try:
        _require_handoff_root_allowed(handoff_service.configured_directory())
        source = handoff_service.validate_file_in_directory(path)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _require_handoff_root_allowed(source)
    return FileResponse(str(source), filename=source.name)


SSE_KEEPALIVE_SECONDS = 15.0


@app.get("/api/events")
async def events():
    async def stream():
        queue = event_bus.subscribe()
        next_event: asyncio.Future | None = None
        try:
            yield "event: hello\ndata: {\"ok\": true}\n\n"
            while True:
                try:
                    # The pending get survives keepalive timeouts, so no event is lost to a cancel.
                    next_event = next_event or asyncio.ensure_future(queue.get())
                    done, _ = await asyncio.wait({next_event}, timeout=SSE_KEEPALIVE_SECONDS)
                    if not done:
                        # Comment frame: EventSource ignores it, idle connections stay visibly alive.
                        yield ": keepalive\n\n"
                        continue
                    event = next_event.result()
                    next_event = None
                except asyncio.CancelledError:
                    resync = getattr(queue, "resync_event", None)
                    if resync is not None:
                        yield f"event: resync_required\ndata: {json.dumps(resync, ensure_ascii=False, allow_nan=False)}\n\n"
                    raise
                yield f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False, allow_nan=False)}\n\n"
        finally:
            if next_event is not None:
                next_event.cancel()
            event_bus.unsubscribe(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/projects")
def list_projects():
    return store.list()


@app.post("/api/projects")
def create_project(request: CreateProjectRequest):
    project = store.create(request.title)
    publish_project(project)
    return project.model_dump(mode="json")


def _preferred_studio_demo_voice():
    voices = voice_library.list()
    for voice in voices:
        if voice.origin == "premade-open-demo" and voice.id == DEFAULT_PREMADE_VOICE_ID:
            return voice
    for voice in voices:
        if voice.origin == "premade-open-demo":
            return voice
    for voice in voices:
        lang = (voice.native_language or "").lower()
        name = voice.name.lower()
        if lang.startswith("zh") or "mandarin" in name or "zh" in name:
            return voice
    return voices[0] if voices else None


@app.post("/api/projects/studio-demo")
def create_studio_demo_project():
    preferred = _preferred_studio_demo_voice()
    project = build_studio_demo_project(reference_voice_path=preferred.path if preferred is not None else None)
    if preferred is not None and project.tracks:
        project.tracks[0].voice_id = preferred.id
    validate_project_editing_invariants(project)
    store.save(project)
    publish_project(project)
    return project.model_dump(mode="json")


@app.get("/api/projects/{project_id}")
def read_project(project_id: str):
    return get_project(project_id).model_dump(mode="json")


class RoomSizeRequest(StrictRequestModel):
    room_size: str


@app.post("/api/projects/{project_id}/master-volume")
def update_master_volume(project_id: str, request: MasterVolumeRequest):
    project = get_project(project_id)
    try:
        volume = set_project_master_volume(project, request.volume)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "master_volume": volume}



@app.post("/api/projects/{project_id}/room-size")
def update_room_size(project_id: str, request: RoomSizeRequest):
    project = get_project(project_id)
    try:
        room_size = set_project_room_size(project, request.room_size)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "room_size": room_size}


def _effect_error(exc: Exception):
    if isinstance(exc, KeyError):
        return HTTPException(404, str(exc))
    return HTTPException(422, str(exc))


@app.post("/api/projects/{project_id}/external-plugin-effects")
def add_external_plugin_effect_endpoint(project_id: str, request: ExternalPluginEffectAddRequest):
    """Inspect and atomically mount a native audio-effect plug-in on one mixer owner."""
    _require_local_or_remote_plugins_allowed()
    from bdf_studio.core.editing import add_external_plugin_effect
    from bdf_studio.engines.plugins import PluginHostError, inspect_plugin_isolated

    try:
        project = get_project(project_id)
        if request.owner == "master":
            owner_ref = None
        elif request.owner == "track":
            target_track = project.track(request.owner_id)
            if target_track.frozen is not None:
                raise FrozenTrackLockError(f"track '{target_track.name}' is frozen; unfreeze it before editing notes, clips, or effects")
            owner_ref = request.owner_id
        else:
            project.bus(request.owner_id)
            owner_ref = request.owner_id
        descriptor = inspect_plugin_isolated(request.path, plugin_name=request.plugin_name or None)
        project = get_project(project_id)
        if request.owner == "track":
            target_track = project.track(request.owner_id)
            if target_track.frozen is not None:
                raise FrozenTrackLockError(f"track '{target_track.name}' is frozen; unfreeze it before editing notes, clips, or effects")
        elif request.owner == "bus":
            project.bus(request.owner_id)
        effect = add_external_plugin_effect(project, descriptor, owner_ref)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, PluginHostError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return effect.model_dump(mode="json")


@app.post("/api/projects/{project_id}/tracks/{track_id}/effects")
def add_track_effect(project_id: str, track_id: str, request: EffectAddRequest):
    project = get_project(project_id)
    try:
        effect = add_effect_operation(project, request.type, track_id)
    except (KeyError, ValueError) as exc:
        raise _effect_error(exc) from exc
    store.save(project)
    publish_project(project)
    return effect.model_dump(mode="json")


@app.patch("/api/projects/{project_id}/tracks/{track_id}/effects/{effect_id}")
def patch_track_effect(project_id: str, track_id: str, effect_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        effect = update_effect_operation(project, effect_id, payload, track_id)
    except (KeyError, ValueError) as exc:
        raise _effect_error(exc) from exc
    store.save(project)
    publish_project(project)
    return effect.model_dump(mode="json")


@app.delete("/api/projects/{project_id}/tracks/{track_id}/effects/{effect_id}")
def remove_track_effect(project_id: str, track_id: str, effect_id: str):
    project = get_project(project_id)
    try:
        delete_effect_operation(project, effect_id, track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"deleted": True, "effect": effect_id}


@app.post("/api/projects/{project_id}/buses/{bus_id}/effects")
def add_bus_effect(project_id: str, bus_id: str, request: EffectAddRequest):
    project = get_project(project_id)
    try:
        effect = add_effect_operation(project, request.type, bus_id)
    except (KeyError, ValueError) as exc:
        raise _effect_error(exc) from exc
    store.save(project)
    publish_project(project)
    return effect.model_dump(mode="json")


@app.patch("/api/projects/{project_id}/buses/{bus_id}/effects/{effect_id}")
def patch_bus_effect(project_id: str, bus_id: str, effect_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        effect = update_effect_operation(project, effect_id, payload, bus_id)
    except (KeyError, ValueError) as exc:
        raise _effect_error(exc) from exc
    store.save(project)
    publish_project(project)
    return effect.model_dump(mode="json")


@app.delete("/api/projects/{project_id}/buses/{bus_id}/effects/{effect_id}")
def remove_bus_effect(project_id: str, bus_id: str, effect_id: str):
    project = get_project(project_id)
    try:
        delete_effect_operation(project, effect_id, bus_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"deleted": True, "effect": effect_id}


@app.get("/api/fx-library")
def read_fx_library():
    return library_payload(library_root(DATA))


@app.put("/api/fx-library/likes/{effect_type}")
def update_fx_like(effect_type: str, request: FxLikeRequest):
    try:
        set_effect_like(library_root(DATA), effect_type, request.liked)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_fx_library_update("like_updated", effect_type=effect_type)
    return library_payload(library_root(DATA))


@app.post("/api/fx-library/recent/{effect_type}")
def update_fx_recent(effect_type: str):
    try:
        record_effect_use(library_root(DATA), effect_type)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_fx_library_update("recent_updated", effect_type=effect_type)
    return library_payload(library_root(DATA))


@app.post("/api/fx-library/chains")
def create_fx_chain(request: FxChainSaveRequest):
    try:
        chain = save_user_chain(library_root(DATA), request.name, request.effects)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_fx_library_update("chain_created", chain=chain)
    return chain


@app.patch("/api/fx-library/chains/{chain_id}")
def patch_fx_chain(chain_id: str, request: FxChainRenameRequest):
    try:
        chain = rename_user_chain(library_root(DATA), chain_id, request.name)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_fx_library_update("chain_renamed", chain=chain)
    return chain


@app.delete("/api/fx-library/chains/{chain_id}")
def remove_fx_chain(chain_id: str):
    try:
        delete_user_chain(library_root(DATA), chain_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_fx_library_update("chain_deleted", chain_id=chain_id)
    return {"deleted": True, "chain": chain_id}


@app.post("/api/projects/{project_id}/apply-fx-chain/{chain_id}")
def apply_project_fx_chain(project_id: str, chain_id: str, request: ApplyFxChainRequest):
    project = get_project(project_id)
    try:
        additions = apply_chain_to_project(project, request.target, chain_id, library_root(DATA))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "effects": [effect.model_dump(mode="json") for effect in additions]}


@app.post("/api/projects/{project_id}/master-effects")
def add_master_effect(project_id: str, request: EffectAddRequest):
    project = get_project(project_id)
    try:
        effect = add_effect_operation(project, request.type, None)
    except (KeyError, ValueError) as exc:
        raise _effect_error(exc) from exc
    store.save(project)
    publish_project(project)
    return effect.model_dump(mode="json")


@app.patch("/api/projects/{project_id}/master-effects/{effect_id}")
def patch_master_effect(project_id: str, effect_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        effect = update_effect_operation(project, effect_id, payload, None)
    except (KeyError, ValueError) as exc:
        raise _effect_error(exc) from exc
    store.save(project)
    publish_project(project)
    return effect.model_dump(mode="json")


@app.delete("/api/projects/{project_id}/master-effects/{effect_id}")
def remove_master_effect(project_id: str, effect_id: str):
    project = get_project(project_id)
    try:
        delete_effect_operation(project, effect_id, None)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"deleted": True, "effect": effect_id}


def merge_atomic_video_state(current: Project, incoming: Project) -> Project:
    """Preserve server-side atomic Video Track operations in an older full-project snapshot.

    Full-project autosaves are user snapshots, not linear database transactions: they may
    legitimately be older while still carrying newer user edits elsewhere. Video import,
    replacement, and detach are server-side atomic operations, so merge those facts without
    discarding ordinary user-editable video controls from the snapshot.
    """
    current_clip = current.video_track.clip
    incoming_clip = incoming.video_track.clip
    if current_clip is None:
        return incoming
    if incoming_clip is None:
        incoming.video_track.clip = current_clip.model_copy(deep=True)
    elif incoming_clip.id != current_clip.id:
        # Replacement creates a new clip id server-side. Keep the replacement identity,
        # media metadata, and detach linkage, while retaining timing/fade/gain edits from
        # the user's snapshot so those user-editable controls are preserved on replacement.
        editable = {
            "start_ticks": incoming_clip.start_ticks,
            "fade_in_ticks": incoming_clip.fade_in_ticks,
            "fade_out_ticks": incoming_clip.fade_out_ticks,
            "gain_db": incoming_clip.gain_db,
            "scale": incoming_clip.scale,
            "offset_x": incoming_clip.offset_x,
            "offset_y": incoming_clip.offset_y,
            "fade_in_ms": incoming_clip.fade_in_ms,
            "fade_out_ms": incoming_clip.fade_out_ms,
        }
        incoming.video_track.clip = current_clip.model_copy(deep=True, update=editable)
    elif current_clip.audio_detached and not incoming_clip.audio_detached:
        incoming_clip.audio_detached = True
        incoming_clip.detached_clip_id = current_clip.detached_clip_id
    elif not current_clip.audio_detached and incoming_clip.audio_detached:
        stale_detached_id = incoming_clip.detached_clip_id
        incoming_clip.audio_detached = False
        incoming_clip.detached_clip_id = None
        if stale_detached_id:
            affected_track_ids: set[str] = set()
            for track in incoming.tracks:
                before = len(track.clips)
                track.clips = [item for item in track.clips if item.id != stale_detached_id]
                if len(track.clips) != before:
                    affected_track_ids.add(track.id)
            incoming.tracks = [
                track for track in incoming.tracks
                if track.id not in affected_track_ids
                or track.clips
                or track.notes
                or track.midi_clips
                or track.vocal_clips
                or track.breaths
            ]

    detached_id = current_clip.detached_clip_id if current_clip.audio_detached else None
    incoming_detached = incoming.video_track.clip
    if detached_id and incoming_detached and incoming_detached.audio_detached:
        incoming_has_clip = any(item.id == detached_id for track in incoming.tracks for item in track.clips)
        if not incoming_has_clip:
            source_track = next((track for track in current.tracks if any(item.id == detached_id for item in track.clips)), None)
            if source_track is not None:
                existing_track = next((track for track in incoming.tracks if track.id == source_track.id), None)
                if existing_track is None:
                    incoming.tracks.append(source_track.model_copy(deep=True))
                else:
                    source_clip = next((item for item in source_track.clips if item.id == detached_id), None)
                    if source_clip is not None:
                        existing_track.clips.append(source_clip.model_copy(deep=True))
    return incoming


def merge_atomic_video_composer_state(current: Project, incoming: Project) -> Project:
    """Preserve server-owned Video Composer chat sessions across full-project snapshots."""
    current_sessions = video_composer_sessions(current)
    incoming_sessions = video_composer_sessions(incoming)
    if not current_sessions:
        return incoming
    merged = {str(session.get("id")): session for session in incoming_sessions if session.get("id")}
    changed = False
    for session in current_sessions:
        session_id = str(session.get("id") or "")
        if not session_id:
            continue
        existing = merged.get(session_id)
        if existing is None or len(session.get("messages") or []) >= len(existing.get("messages") or []):
            merged[session_id] = session
            changed = True
    if changed or len(merged) != len(incoming_sessions):
        ordered = sorted(merged.values(), key=lambda item: float(item.get("created_at") or 0.0))
        metadata = dict(incoming.metadata or {})
        metadata["video_composer_sessions"] = ordered
        incoming.metadata = metadata
    return incoming


def _envelope_signature(points: list[Any]) -> list[tuple[int, float, str, bool | None, float | None]]:
    return [
        (
            int(p.ticks),
            float(p.value),
            str(p.curve),
            getattr(p, "voiced", None),
            getattr(p, "absolute_pitch", None),
        )
        for p in points
    ]


def _merge_track_level_vocal_automation_for_put(current: Project | None, incoming: Project) -> None:
    """Propagate edited track-level vocal automation into durable clip lanes on PUT."""
    current_tracks = {track.id: track for track in (current.tracks if current is not None else [])}
    for track in incoming.tracks:
        if track.type != TrackType.VOCAL or not track.vocal_clips:
            continue
        cur_track = current_tracks.get(track.id)
        cur_clips = {clip.id: clip for clip in (cur_track.vocal_clips if cur_track is not None else [])}
        any_track_lane_edited = False
        for lane in CLIP_VOCAL_CONTROL_LANES:
            incoming_track_pts = list(getattr(track.automation, lane) or [])
            if not incoming_track_pts:
                continue
            if cur_track is not None:
                cur_track_pts = list(getattr(cur_track.automation, lane) or [])
                if _envelope_signature(incoming_track_pts) == _envelope_signature(cur_track_pts):
                    continue
            clips_unchanged = True
            for clip in track.vocal_clips:
                cur_clip = cur_clips.get(clip.id)
                cur_pts = list(getattr(cur_clip.automation, lane) or []) if cur_clip is not None else []
                inc_pts = list(getattr(clip.automation, lane) or [])
                if _envelope_signature(inc_pts) != _envelope_signature(cur_pts):
                    clips_unchanged = False
                    break
            if clips_unchanged:
                for clip in track.vocal_clips:
                    c_start = int(clip.start_ticks)
                    c_end = c_start + int(clip.duration_ticks)
                    if any(c_start <= int(p.ticks) < c_end for p in incoming_track_pts):
                        setattr(clip.automation, lane, [])
                        any_track_lane_edited = True
        ensure_track_vocal_clip_integrity(
            track,
            incoming.ppq,
            prefer_track_points=any_track_lane_edited,
        )


def _assert_finite_json_value(value: Any, path: str = "payload") -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise HTTPException(422, f"{path} must contain only finite numbers")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _assert_finite_json_value(item, f"{path}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _assert_finite_json_value(item, f"{path}[{index}]")


def _project_has_external_plugins(project: Project) -> bool:
    for effect in project.master_effects:
        if effect.type == "external_plugin" or effect.external_plugin is not None:
            return True
    for bus in project.buses:
        for effect in bus.effects:
            if effect.type == "external_plugin" or effect.external_plugin is not None:
                return True
    for track in project.tracks:
        for effect in track.effects:
            if effect.type == "external_plugin" or effect.external_plugin is not None:
                return True
    return False


def _is_allowed_workspace_media_path(raw_path: str) -> bool:
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return True
    try:
        resolved = Path(cleaned).expanduser().resolve()
    except OSError:
        return False
    allowed_roots = [DATA.resolve(), UPLOADS.resolve(), RENDERS.resolve(), PREMADE_VOICE_ROOT.resolve()]
    return any(resolved == root or resolved.is_relative_to(root) for root in allowed_roots)


def _collect_project_media_paths(project: Project) -> set[str]:
    paths: set[str] = set()
    if project.video_track and project.video_track.clip and project.video_track.clip.path:
        paths.add(str(project.video_track.clip.path))
    for track in project.tracks:
        if track.reference_voice_path:
            paths.add(str(track.reference_voice_path))
        if track.render_path:
            paths.add(str(track.render_path))
        for clip in track.clips:
            if clip.path:
                paths.add(str(clip.path))
        for vclip in track.vocal_clips:
            if vclip.render_path:
                paths.add(str(vclip.render_path))
        for uvoice in track.unison_voices:
            if uvoice.reference_voice_path:
                paths.add(str(uvoice.reference_voice_path))
    return paths


def _enforce_remote_project_security(project: Project, existing: Project | None = None) -> None:
    if not is_remote_mode():
        return
    if _project_has_external_plugins(project):
        _require_local_or_remote_plugins_allowed()
    existing_paths = _collect_project_media_paths(existing) if existing is not None else set()
    for media_path in _collect_project_media_paths(project):
        if media_path in existing_paths:
            continue
        if not _is_allowed_workspace_media_path(media_path):
            raise HTTPException(
                403,
                "media path outside workspace data directory is not allowed in remote mode",
            )


def _merge_stale_external_edits(current: Project, incoming: Project) -> Project:
    """Preserve non-conflicting external CLI/MCP edits when a stale whole-project PUT arrives."""
    incoming_tracks = {track.id: track for track in incoming.tracks}
    for current_track in current.tracks:
        incoming_track = incoming_tracks.get(current_track.id)
        if incoming_track is None:
            continue
        incoming_notes_by_id = {note.id: note for note in incoming_track.notes}
        existing_note_ids = set(incoming_notes_by_id.keys())
        for cur_note in current_track.notes:
            inc_note = incoming_notes_by_id.get(cur_note.id)
            if inc_note is not None:
                # Preserve external CLI/MCP lyric/phoneme/pronunciation updates on unmoved notes.
                if (
                    inc_note.start_ticks == cur_note.start_ticks
                    and inc_note.duration_ticks == cur_note.duration_ticks
                    and inc_note.pitch == cur_note.pitch
                ):
                    if cur_note.lyric != inc_note.lyric:
                        inc_note.lyric = cur_note.lyric
                    if cur_note.lyric_verses != inc_note.lyric_verses:
                        inc_note.lyric_verses = dict(cur_note.lyric_verses)
                    if cur_note.phonemes != inc_note.phonemes:
                        inc_note.phonemes = [p.model_copy(deep=True) for p in cur_note.phonemes]
                    if cur_note.language != inc_note.language:
                        inc_note.language = cur_note.language
                continue
            if incoming_track.type == TrackType.VOCAL:
                overlaps = any(
                    cur_note.start_ticks < other.end_ticks and cur_note.end_ticks > other.start_ticks
                    for other in incoming_track.notes
                )
                if overlaps:
                    continue
            incoming_track.notes.append(cur_note.model_copy(deep=True))
            existing_note_ids.add(cur_note.id)
        incoming_track.notes.sort(key=lambda n: (n.start_ticks, n.pitch, n.id))

        existing_breath_ids = {breath.id for breath in incoming_track.breaths}
        for cur_breath in current_track.breaths:
            if cur_breath.id not in existing_breath_ids:
                incoming_track.breaths.append(cur_breath.model_copy(deep=True))
                existing_breath_ids.add(cur_breath.id)
        incoming_track.breaths.sort(key=lambda b: (b.start_ticks, b.id))

        existing_vc_ids = {vc.id for vc in incoming_track.vocal_clips}
        for cur_vc in current_track.vocal_clips:
            if cur_vc.id in existing_vc_ids:
                continue
            overlaps = any(
                cur_vc.start_ticks < other.end_ticks and cur_vc.end_ticks > other.start_ticks
                for other in incoming_track.vocal_clips
            )
            if not overlaps:
                incoming_track.vocal_clips.append(cur_vc.model_copy(deep=True))
                existing_vc_ids.add(cur_vc.id)
        incoming_track.vocal_clips.sort(key=lambda c: (c.start_ticks, c.id))
        if incoming_track.type == TrackType.VOCAL and incoming_track.vocal_clips:
            ensure_track_vocal_clip_integrity(incoming_track)

        existing_clip_ids = {clip.id for clip in incoming_track.clips}
        for cur_clip in current_track.clips:
            if cur_clip.id not in existing_clip_ids and not cur_clip.created_by_job_id:
                incoming_track.clips.append(cur_clip.model_copy(deep=True))
                existing_clip_ids.add(cur_clip.id)

        existing_mc_ids = {mc.id for mc in incoming_track.midi_clips}
        for cur_mc in current_track.midi_clips:
            if cur_mc.id not in existing_mc_ids:
                incoming_track.midi_clips.append(cur_mc.model_copy(deep=True))
                existing_mc_ids.add(cur_mc.id)

    # Preserve externally added/updated chord_track clips
    if current.chord_track and current.chord_track.clips:
        inc_chord_clips = incoming.chord_track.clips
        inc_chord_by_id = {clip.id: clip for clip in inc_chord_clips}
        for cur_cclip in current.chord_track.clips:
            existing_cc = inc_chord_by_id.get(cur_cclip.id)
            if existing_cc is not None:
                if cur_cclip.chords != existing_cc.chords:
                    existing_cc.chords = [ch.model_copy(deep=True) for ch in cur_cclip.chords]
                continue
            overlaps = any(
                cur_cclip.start_ticks < other.start_ticks + other.duration_ticks
                and cur_cclip.start_ticks + cur_cclip.duration_ticks > other.start_ticks
                for other in inc_chord_clips
            )
            if not overlaps:
                inc_chord_clips.append(cur_cclip.model_copy(deep=True))
                inc_chord_by_id[cur_cclip.id] = inc_chord_clips[-1]
        inc_chord_clips.sort(key=lambda c: (c.start_ticks, c.id))
        if current.chord_track.visible and inc_chord_clips:
            incoming.chord_track.visible = True

    # Preserve externally added tempo_map points and signature_map entries
    if current.tempo_map:
        inc_tempo_ticks = {int(pt.ticks) for pt in incoming.tempo_map}
        for cur_pt in current.tempo_map:
            if int(cur_pt.ticks) not in inc_tempo_ticks:
                incoming.tempo_map.append(cur_pt.model_copy(deep=True))
                inc_tempo_ticks.add(int(cur_pt.ticks))
        incoming.tempo_map.sort(key=lambda pt: pt.ticks)
    if current.signature_map:
        inc_sig_bars = {int(pt.bar) for pt in incoming.signature_map}
        for cur_sig in current.signature_map:
            if int(cur_sig.bar) not in inc_sig_bars:
                incoming.signature_map.append(cur_sig.model_copy(deep=True))
                inc_sig_bars.add(int(cur_sig.bar))
        incoming.signature_map.sort(key=lambda pt: pt.bar)

    existing_bus_ids = {bus.id for bus in incoming.buses}
    for cur_bus in current.buses:
        if cur_bus.id not in existing_bus_ids:
            incoming.buses.append(cur_bus.model_copy(deep=True))
            existing_bus_ids.add(cur_bus.id)
    return incoming


@app.put("/api/projects/{project_id}")
def update_project(project_id: str, payload: dict[str, Any], request: Request):
    # Validate the complete project graph before saving. This endpoint is used by the
    # workstation for undoable high-level operations; atomic note endpoints below are
    # preferred for editing.
    _assert_finite_json_value(payload)
    try:
        project = Project.model_validate(payload)
    except ValidationError as exc:
        detail = [{"loc": list(error.get("loc", ())), "msg": error.get("msg", "invalid value"), "type": error.get("type", "value_error")} for error in exc.errors(include_url=False)]
        raise HTTPException(422, detail) from exc
    if project.id != project_id:
        raise HTTPException(400, "project id mismatch")
    validate_project_editing_invariants(project)
    try:
        validate_chord_track(project)
        validate_video_track(project)
        if project.metadata:
            raw_mv = project.metadata.get("mv")
            if raw_mv is not None:
                try:
                    MvScene.model_validate(raw_mv)
                except ValidationError as mv_exc:
                    raise ValueError(f"invalid MV scene metadata: {mv_exc.errors(include_url=False)[0].get('msg', 'invalid value')}") from mv_exc
            raw_pl = project.metadata.get("playback_loop")
            if raw_pl is not None:
                if not isinstance(raw_pl, dict):
                    raise ValueError("playback_loop metadata must be an object")
                pl_s = raw_pl.get("start")
                pl_e = raw_pl.get("end")
                pl_en = raw_pl.get("enabled", True)
                if isinstance(pl_s, bool) or not isinstance(pl_s, int) or pl_s < 0:
                    raise ValueError("playback_loop start must be a non-negative integer")
                if isinstance(pl_e, bool) or not isinstance(pl_e, int) or pl_e <= pl_s:
                    raise ValueError("playback_loop end must be an integer greater than start")
                if not isinstance(pl_en, bool):
                    raise ValueError("playback_loop enabled must be a boolean")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        current = store.get(project_id)
        _enforce_remote_project_security(project, current)
        expected_version_header = (
            request.headers.get("if-match") or request.headers.get("x-bdf-expected-updated-at") or ""
        ).strip().strip('"')
        if expected_version_header and expected_version_header != "*":
            try:
                expected_ts = float(expected_version_header)
            except ValueError as exc:
                raise HTTPException(400, "invalid If-Match / X-BDF-Expected-Updated-At header") from exc
            if expected_ts + 1e-6 < float(current.updated_at or 0.0):
                raise HTTPException(
                    409,
                    detail={
                        "message": "project was modified concurrently; reload or merge before saving",
                        "current_updated_at": current.updated_at,
                    },
                )
        if project.updated_at + 1e-6 < current.updated_at:
            project = merge_atomic_video_state(current, project)
            project = _merge_stale_external_edits(current, project)
        project = merge_atomic_video_composer_state(current, project)
        project = merge_unacknowledged_render_outputs(current, project)
        _merge_track_level_vocal_automation_for_put(current, project)
        try:
            retarget_warp_markers_for_tempo_change(current, project, UPLOADS)
        except ValueError as exc:
            raise HTTPException(422, f"tempo-following warp re-render failed: {exc}") from exc
        validate_project_editing_invariants(project)
    except KeyError as exc:
        raise HTTPException(404, f"project not found: {project_id}") from exc
    store.save(project)
    publish_project(project)
    return project.model_dump(mode="json")


@app.patch("/api/projects/{project_id}/organization")
def update_project_organization(project_id: str, request: ProjectOrganizationRequest):
    try:
        project = store.get(project_id)
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc
    metadata = dict(project.metadata or {})
    if request.pinned is not None:
        metadata["pinned"] = bool(request.pinned)
    if request.tags is not None:
        metadata["tags"] = normalize_project_tags(request.tags)
    if request.folders is not None:
        metadata["folders"] = normalize_project_folders(request.folders)
    project.metadata = metadata
    project.save(store.path_for(project.id))
    publish_project(project)
    return project.model_dump(mode="json")


@app.get("/api/builtin-project-templates")
def list_builtin_project_templates() -> list[dict[str, Any]]:
    return builtin_project_template_catalog()


@app.post("/api/projects/builtin-templates/{template_id}")
def create_builtin_template_project(template_id: str, request: BuiltinTemplateProjectCreateRequest):
    try:
        project = build_builtin_project_template(template_id, request.title, request.locale)
    except KeyError as exc:
        raise HTTPException(404, "built-in project template not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    validate_project_editing_invariants(project)
    store.save(project)
    publish_project(project)
    return project.model_dump(mode="json")


def _template_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, KeyError):
        return HTTPException(404, "template not found")
    return HTTPException(422, str(exc))


def _template_export_cache_path(template_id: str, name: str) -> Path:
    safe_name = sanitize_filename_component(name, fallback="template", preserve_spaces=True, max_length=96)
    safe_id = "".join(ch for ch in template_id if ch.isalnum() or ch in {"_", "-"})
    return TEMPLATE_EXPORTS / f"{safe_id}-{safe_name}{TEMPLATE_PACKAGE_SUFFIX}"


@app.get("/api/templates")
def list_project_templates(query: str = ""):
    return template_library.list_templates(query)


@app.post("/api/templates/import")
async def import_template_package(file: Annotated[UploadFile, File(...)]):
    filename = file.filename or ""
    if not filename.lower().endswith(TEMPLATE_PACKAGE_SUFFIX):
        raise HTTPException(422, f"template package filename must end with {TEMPLATE_PACKAGE_SUFFIX}")
    temporary: Path | None = None
    try:
        max_bytes = min(MAX_TEMPLATE_PACKAGE_UNCOMPRESSED_BYTES, _max_upload_bytes("media"))
        temporary = await _stream_upload_to_tempfile(
            file,
            prefix="bdf-studio-template-upload-",
            suffix=TEMPLATE_PACKAGE_SUFFIX,
            max_bytes=max_bytes,
        )
        template = await asyncio.to_thread(template_library.import_template, temporary)
        publish_template_library_update("imported", template)
        return template
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@app.get("/api/templates/{template_id}/export")
def export_template_package(template_id: str):
    try:
        metadata = template_library.get_template(template_id)
        target = _template_export_cache_path(template_id, str(metadata.get("name") or "template"))
        result = template_library.export_template(template_id, target)
    except Exception as exc:
        raise _template_http_error(exc) from exc
    download_name = sanitize_filename_component(str(metadata.get("name") or "template"), fallback="template", preserve_spaces=True, max_length=96) + TEMPLATE_PACKAGE_SUFFIX
    return FileResponse(result["path"], filename=download_name, media_type="application/zip")


@app.post("/api/desktop/import/template")
def desktop_import_template_package(payload: DesktopTemplateImportRequest, request: Request):
    _desktop_file_manager(request)
    try:
        path = validate_readable_file(payload.path, {".zip"}, "template package")
        template = template_library.import_template(path)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_template_library_update("imported", template)
    return template


@app.post("/api/desktop/export/template")
def desktop_export_template_package(payload: DesktopTemplateExportRequest, request: Request):
    _desktop_file_manager(request)
    try:
        target = validate_export_target(payload.target_path, "template package export target")
        return template_library.export_template(payload.template_id, target)
    except KeyError as exc:
        raise HTTPException(404, "template not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/templates")
def save_project_template(project_id: str, request: TemplateSaveRequest):
    from bdf_studio.core.voice_library import PREMADE_VOICE_ROOT

    try:
        project = store.get(project_id)
        allowed_roots = [DATA, PREMADE_VOICE_ROOT, store.root.parent, template_library.root.parent]
        template = template_library.save_template(
            project,
            request.name,
            request.description,
            request.tags,
            voice_profiles=voice_library.list(),
            allowed_media_roots=allowed_roots,
        )
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_template_library_update("created", template)
    return template


@app.post("/api/templates/{template_id}/instantiate")
def instantiate_project_template(template_id: str, request: TemplateInstantiateRequest):
    try:
        project = template_library.instantiate(template_id, store, request.title)
    except KeyError as exc:
        raise HTTPException(404, "template not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_project(project)
    return project.model_dump(mode="json")


@app.delete("/api/templates/{template_id}")
def delete_project_template(template_id: str):
    try:
        deleted = template_library.delete_template(template_id)
    except KeyError as exc:
        raise HTTPException(404, "template not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, "template not found")
    safe_id = "".join(ch for ch in template_id if ch.isalnum() or ch in {"_", "-"})
    for path in TEMPLATE_EXPORTS.glob(f"{safe_id}-*{TEMPLATE_PACKAGE_SUFFIX}"):
        path.unlink(missing_ok=True)
    publish_template_library_update("deleted", template_id=template_id)
    return {"ok": True}


@app.get("/api/samples")
def list_sample_clips(query: str = ""):
    return sample_library.list_samples(query)


@app.post("/api/projects/{project_id}/samples/midi")
def save_midi_sample(project_id: str, request: MidiSampleSaveRequest):
    try:
        project = store.get(project_id)
        sample = sample_library.save_midi_sample(project, request.clip_id, request.name, request.description, request.tags)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_sample_library_update("created", sample)
    return sample


@app.post("/api/projects/{project_id}/samples/vocal")
def save_vocal_sample(project_id: str, request: VocalSampleSaveRequest):
    try:
        project = store.get(project_id)
        sample = sample_library.save_vocal_sample(project, request.track_id, request.clip_id, request.name, request.description, request.tags)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_sample_library_update("created", sample)
    return sample


@app.post("/api/projects/{project_id}/samples/arrangement")
def save_arrangement_sample(project_id: str, request: ArrangementSampleSaveRequest):
    try:
        project = store.get(project_id)
        sample = sample_library.save_arrangement_sample(project, request.track_id, request.start_ticks, request.end_ticks, request.name, request.description, request.tags)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_sample_library_update("created", sample)
    return sample


@app.post("/api/projects/{project_id}/samples/{sample_id}/insert")
def insert_sample_clip(project_id: str, sample_id: str, request: SampleInsertRequest):
    try:
        project = store.get(project_id)
        result = sample_library.insert_sample(project, sample_id, request.target_track_id, request.start_ticks)
        store.save(project)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_project(project)
    payload = {key: (value.model_dump(mode="json") if hasattr(value, "model_dump") else value) for key, value in result.items() if key != "project"}
    payload["project"] = project.model_dump(mode="json")
    return payload


class AudioSampleSaveRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    clip_id: str
    name: str = ""
    description: str = ""
    tags: list[str] | None = None
    start_ticks: int | None = None
    end_ticks: int | None = None


class VideoSampleSaveRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    name: str = ""
    description: str = ""
    tags: list[str] | None = None


class AudioSampleInsertRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    start_ticks: int
    target_track_id: str | None = None


class VideoSampleInsertRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    start_ticks: int


@app.post("/api/projects/{project_id}/samples/audio")
def save_audio_sample(project_id: str, request: AudioSampleSaveRequest):
    try:
        project = store.get(project_id)
        sample = sample_library.save_audio_sample(project, request.clip_id, request.name, request.description, request.tags, request.start_ticks, request.end_ticks)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_sample_library_update("created", sample)
    return sample


@app.post("/api/projects/{project_id}/samples/video")
def save_video_sample(project_id: str, request: VideoSampleSaveRequest):
    try:
        project = store.get(project_id)
        sample = sample_library.save_video_sample(project, request.name, request.description, request.tags)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_sample_library_update("created", sample)
    return sample


@app.post("/api/projects/{project_id}/samples/{sample_id}/insert-audio")
def insert_audio_sample_clip(project_id: str, sample_id: str, request: AudioSampleInsertRequest):
    try:
        project = store.get(project_id)
        result = sample_library.insert_audio_sample(project, sample_id, request.start_ticks, request.target_track_id)
        store.save(project)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_project(project)
    return {"kind": "audio", "clip": result["clip"].model_dump(mode="json"), "track": result["track"].model_dump(mode="json"), "project": project.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/samples/{sample_id}/insert-video")
def insert_video_sample_clip(project_id: str, sample_id: str, request: VideoSampleInsertRequest):
    try:
        project = store.get(project_id)
        result = sample_library.insert_video_sample(project, sample_id, request.start_ticks)
        store.save(project)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_project(project)
    return {"kind": "video", "clip": result["clip"].model_dump(mode="json"), "project": project.model_dump(mode="json")}


@app.get("/api/samples/{sample_id}/media")
def sample_media_file(sample_id: str) -> FileResponse:
    """Serve the immutable library media copy for real browser audition."""
    try:
        path = sample_library.resolve_media_file(sample_id)
    except KeyError as exc:
        raise HTTPException(404, "sample not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    media_type = "video/mp4" if path.suffix.lower() in {".mp4", ".m4v"} else "video/webm" if path.suffix.lower() == ".webm" else "application/octet-stream"
    if path.suffix.lower() in {".wav", ".wave"}:
        media_type = "audio/wav"
    elif path.suffix.lower() in {".mp3"}:
        media_type = "audio/mpeg"
    elif path.suffix.lower() in {".ogg", ".oga"}:
        media_type = "audio/ogg"
    elif path.suffix.lower() in {".flac"}:
        media_type = "audio/flac"
    return FileResponse(path, media_type=media_type)


@app.delete("/api/samples/{sample_id}")
def delete_sample_clip(sample_id: str):
    try:
        deleted = sample_library.delete_sample(sample_id, projects_dir=store.root)
    except KeyError as exc:
        raise HTTPException(404, "sample not found") from exc
    except (SampleInUseError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, "sample not found")
    publish_sample_library_update("deleted", sample_id=sample_id)
    return {"ok": True}


@app.post("/api/projects/{project_id}/duplicate")
def duplicate_project(project_id: str):
    try:
        source = store.get(project_id)
    except KeyError as exc:
        raise HTTPException(404, "project not found") from exc
    duplicate = Project.model_validate(source.model_dump())
    duplicate.id = new_id("project")
    duplicate.title = f"{source.title} Copy"
    duplicate.metadata = dict(source.metadata or {})
    duplicate.metadata["pinned"] = False
    duplicate = template_library.detach_instance_assets(duplicate)
    duplicate.touch()
    try:
        store.save(duplicate)
    except Exception:
        template_library.cleanup_instance_assets(duplicate.id, store=store)
        raise
    publish_project(duplicate)
    return duplicate.model_dump(mode="json")


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str):
    try:
        deleted = store.delete(project_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, "project not found")
    template_library.cleanup_instance_assets(project_id, store=store)
    event_bus.publish("project_deleted", {"project_id": project_id})
    return {"ok": True}


@app.post("/api/projects/{project_id}/tracks")
def create_track(project_id: str, request: CreateTrackRequest):
    project = get_project(project_id)
    try:
        from bdf_studio.engines.diffsinger import resolve_diffsinger_quality_steps

        resolved_steps = resolve_diffsinger_quality_steps(
            quality=request.diffsinger_quality,
            steps=request.diffsinger_steps,
        )
        track = project.add_track(
            Track(
                name=request.name,
                type=request.type,
                language=request.language,
                color=request.color,
                vocal_engine=request.vocal_engine,
                diffsinger_voicebank_id=request.diffsinger_voicebank_id,
                diffsinger_vocoder_id=request.diffsinger_vocoder_id,
                diffsinger_speaker_mix=dict(request.diffsinger_speaker_mix),
                diffsinger_steps=resolved_steps,
                diffsinger_depth=request.diffsinger_depth,
                diffsinger_language=request.diffsinger_language,
            )
        )
        validate_project_editing_invariants(project)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return track.model_dump(mode="json")


@app.patch("/api/projects/{project_id}/tracks/{track_id}")
def patch_track(project_id: str, track_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    existing_snapshot = project.model_copy(deep=True) if is_remote_mode() else None
    try:
        track = update_track_operation(project, track_id, payload)
        _enforce_remote_project_security(project, existing_snapshot)
        validate_project_editing_invariants(project)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return track.model_dump(mode="json")


def _bus_error(exc: Exception):
    if isinstance(exc, KeyError):
        return HTTPException(404, str(exc))
    return HTTPException(422, str(exc))


@app.post("/api/projects/{project_id}/buses")
def create_project_bus(project_id: str, request: CreateBusRequest):
    project = get_project(project_id)
    try:
        bus = create_bus_operation(project, request.name or None, request.color or None)
        validate_project_editing_invariants(project)
    except (KeyError, ValueError) as exc:
        raise _bus_error(exc) from exc
    store.save(project)
    publish_project(project)
    return bus.model_dump(mode="json")


@app.patch("/api/projects/{project_id}/buses/{bus_id}")
def patch_project_bus(project_id: str, bus_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        bus = update_bus_operation(project, bus_id, payload)
        validate_project_editing_invariants(project)
    except (KeyError, ValueError) as exc:
        raise _bus_error(exc) from exc
    store.save(project)
    publish_project(project)
    return bus.model_dump(mode="json")


@app.delete("/api/projects/{project_id}/buses/{bus_id}")
def delete_project_bus(project_id: str, bus_id: str):
    project = get_project(project_id)
    try:
        delete_bus_operation(project, bus_id)
        validate_project_editing_invariants(project)
    except (KeyError, ValueError) as exc:
        raise _bus_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"deleted": True, "bus": bus_id, "project": project.model_dump(mode="json")}


def _video_error(exc: Exception):
    if isinstance(exc, KeyError):
        return HTTPException(404, str(exc))
    return HTTPException(422, str(exc))


async def _uploaded_video_temp(file: UploadFile) -> Path:
    safe_name = sanitize_filename_component(file.filename or "video.mp4", fallback="video.mp4")
    raw_suffix = Path(safe_name).suffix.lower()
    suffix = raw_suffix if re.fullmatch(r"\.[a-z0-9]{1,8}", raw_suffix) else ".mp4"
    UPLOADS.mkdir(parents=True, exist_ok=True)
    temporary = UPLOADS / f"{new_id('uploadtmp')}{suffix}"
    await _stream_upload_to_path(file, temporary, _max_upload_bytes("media"))
    return temporary


@app.patch("/api/projects/{project_id}/video-track")
def patch_video_track(project_id: str, request: VideoTrackConfigRequest):
    project = get_project(project_id)
    try:
        state = configure_video_track(project, request.visible, request.mute, request.solo, request.volume)
    except Exception as exc:
        raise _video_error(exc) from exc
    store.save(project)
    publish_project(project)
    return state.model_dump(mode="json")


@app.post("/api/projects/{project_id}/video-track/import")
async def import_video_track_clip(project_id: str, file: Annotated[UploadFile, File(...)], start_ticks: int = Form(0)):
    project = await asyncio.to_thread(get_project, project_id)
    temporary = await _uploaded_video_temp(file)
    try:
        clip = await asyncio.to_thread(import_video_clip, project, temporary, UPLOADS, start_ticks, Path(file.filename or "").stem, move_source=True)
    except Exception as exc:
        raise _video_error(exc) from exc
    finally:
        temporary.unlink(missing_ok=True)
    await asyncio.to_thread(store.save, project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/video-track/replace")
async def replace_video_track_clip(project_id: str, file: Annotated[UploadFile, File(...)]):
    project = await asyncio.to_thread(get_project, project_id)
    temporary = await _uploaded_video_temp(file)
    try:
        clip = await asyncio.to_thread(replace_video_clip, project, temporary, UPLOADS, Path(file.filename or "").stem, move_source=True)
    except Exception as exc:
        raise _video_error(exc) from exc
    finally:
        temporary.unlink(missing_ok=True)
    await asyncio.to_thread(store.save, project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.patch("/api/projects/{project_id}/video-track/clip")
def patch_video_track_clip(project_id: str, request: VideoClipPatchRequest):
    project = get_project(project_id)
    try:
        clip = update_video_clip(project, request.model_dump(exclude_unset=True))
    except Exception as exc:
        raise _video_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/video-track/detach-audio")
def detach_video_track_audio(project_id: str):
    project = get_project(project_id)
    try:
        clip = detach_video_audio(project, UPLOADS)
    except Exception as exc:
        raise _video_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/video-track/reattach-audio")
def reattach_video_track_audio(project_id: str):
    project = get_project(project_id)
    try:
        clip = reattach_video_audio(project)
    except Exception as exc:
        raise _video_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.get("/api/projects/{project_id}/video-composer")
def get_video_composer_state(project_id: str):
    project = get_project(project_id)
    try:
        return {"sessions": video_composer_sessions(project)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/video-composer/sessions")
def create_video_composer_chat_session(project_id: str, request: VideoComposerSessionRequest):
    project = get_project(project_id)
    if project.video_track.clip is None:
        raise HTTPException(422, "Video Composer requires an imported video")
    session = create_video_composer_session(project, request.title)
    store.save(project)
    publish_project(project)
    return session


@app.post("/api/projects/{project_id}/video-composer/sessions/{session_id}/generate-music")
async def generate_video_composer_music(project_id: str, session_id: str, request: VideoComposerGenerateRequest):
    project = await asyncio.to_thread(get_project, project_id)
    try:
        existing_session = get_video_composer_session(project, session_id)
        prior_prompts = [message.get("text", "") for message in existing_session.get("messages", []) if message.get("role") == "user"]
        prepared = await asyncio.to_thread(
            prepare_video_music_scoring,
            project,
            request.prompt,
            request.use_loop,
            prior_prompts,
            request.backend,
            flash_client=render_service.flash_client,
        )
        job = await asyncio.to_thread(
            render_service.create_job,
            project.id,
            RenderMode.TEXT2MUSIC,
            caption=prepared["caption"],
            duration_seconds=prepared["duration_seconds"],
            arrangement_start_ticks=prepared["start_ticks"],
            music_backend=request.backend,
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        async with async_project_mutation_lock(store, project_id):
            project = await asyncio.to_thread(get_project, project_id)
            record_video_composer_generation(project, session_id, request.prompt, prepared, job.id)
            await asyncio.to_thread(store.save, project)
    except Exception as exc:
        try:
            await asyncio.to_thread(render_service.cancel_job, job.id)
        except Exception:
            pass
        if isinstance(exc, KeyError):
            raise HTTPException(404, str(exc)) from exc
        if isinstance(exc, ValueError):
            raise HTTPException(422, str(exc)) from exc
        raise
    publish_project(project)
    render_service.enqueue_job(job.id)
    return {
        "session": get_video_composer_session(project, session_id),
        "job": job.model_dump(mode="json"),
        "analysis": prepared["analysis"],
        "caption": prepared["caption"],
    }


def _unison_error(exc: Exception):
    if isinstance(exc, KeyError):
        return HTTPException(404, str(exc))
    return HTTPException(422, str(exc))


@app.post("/api/projects/{project_id}/tracks/{track_id}/unison/configure")
def configure_track_unison(project_id: str, track_id: str, request: UnisonConfigureRequest):
    project = get_project(project_id)
    try:
        track = configure_unison(project, track_id, request.enabled, request.offset_ms, request.spread)
        validate_project_editing_invariants(project)
    except Exception as exc:
        raise _unison_error(exc) from exc
    store.save(project)
    publish_project(project)
    return track.model_dump(mode="json")


@app.post("/api/projects/{project_id}/tracks/{track_id}/unison/voices")
def add_track_unison_voice(project_id: str, track_id: str, request: UnisonVoiceAddRequest):
    project = get_project(project_id)
    try:
        voice = add_unison_voice(project, track_id, request.voice_id, request.reference_voice_path, request.gain)
        validate_project_editing_invariants(project)
    except Exception as exc:
        raise _unison_error(exc) from exc
    store.save(project)
    publish_project(project)
    return voice.model_dump(mode="json")


@app.patch("/api/projects/{project_id}/tracks/{track_id}/unison/voices/{voice_row_id}")
def patch_track_unison_voice(project_id: str, track_id: str, voice_row_id: str, request: UnisonVoicePatchRequest):
    project = get_project(project_id)
    try:
        voice = update_unison_voice(project, track_id, voice_row_id, request.model_dump(exclude_unset=True))
        validate_project_editing_invariants(project)
    except Exception as exc:
        raise _unison_error(exc) from exc
    store.save(project)
    publish_project(project)
    return voice.model_dump(mode="json")


@app.delete("/api/projects/{project_id}/tracks/{track_id}/unison/voices/{voice_row_id}")
def delete_track_unison_voice(project_id: str, track_id: str, voice_row_id: str):
    project = get_project(project_id)
    try:
        delete_unison_voice(project, track_id, voice_row_id)
        validate_project_editing_invariants(project)
    except Exception as exc:
        raise _unison_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"ok": True}


@app.post("/api/projects/{project_id}/tracks/{track_id}/unison/voices/{voice_row_id}/duplicate")
def duplicate_track_unison_voice(project_id: str, track_id: str, voice_row_id: str):
    project = get_project(project_id)
    try:
        voice = duplicate_unison_voice(project, track_id, voice_row_id)
        validate_project_editing_invariants(project)
    except Exception as exc:
        raise _unison_error(exc) from exc
    store.save(project)
    publish_project(project)
    return voice.model_dump(mode="json")


@app.post("/api/projects/{project_id}/tracks/{track_id}/unison/voices/{voice_row_id}/reorder")
def reorder_track_unison_voice(project_id: str, track_id: str, voice_row_id: str, request: UnisonReorderRequest):
    project = get_project(project_id)
    try:
        reorder_unison_voice(project, track_id, voice_row_id, request.direction)
        validate_project_editing_invariants(project)
    except Exception as exc:
        raise _unison_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"ok": True}


@app.get("/api/unison-presets")
def list_unison_presets():
    return [preset.model_dump(mode="json") for preset in voice_library.list_unison_presets()]


@app.post("/api/projects/{project_id}/tracks/{track_id}/unison/presets")
def save_track_unison_preset(project_id: str, track_id: str, request: UnisonPresetSaveRequest):
    project = get_project(project_id)
    try:
        snapshot = unison_preset_snapshot(project, track_id)
        preset = voice_library.save_unison_preset(request.name, request.tags, request.language, snapshot["offset_ms"], snapshot["spread"], snapshot["voices"])
    except Exception as exc:
        raise _unison_error(exc) from exc
    event_bus.publish("voice_library", {"action": "unison_preset_saved", "preset": preset.model_dump(mode="json")})
    return preset.model_dump(mode="json")


@app.patch("/api/unison-presets/{preset_id}")
def patch_unison_preset(preset_id: str, request: UnisonPresetPatchRequest):
    try:
        preset = voice_library.update_unison_preset(preset_id, request.name, request.tags, request.language)
    except Exception as exc:
        raise _unison_error(exc) from exc
    event_bus.publish("voice_library", {"action": "unison_preset_updated", "preset": preset.model_dump(mode="json")})
    return preset.model_dump(mode="json")


@app.delete("/api/unison-presets/{preset_id}")
def delete_unison_preset_endpoint(preset_id: str):
    try:
        preset = voice_library.delete_unison_preset(preset_id)
    except Exception as exc:
        raise _unison_error(exc) from exc
    event_bus.publish("voice_library", {"action": "unison_preset_deleted", "preset_id": preset_id})
    return {"ok": True, "deleted": preset.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/tracks/{track_id}/unison/apply-preset")
def apply_track_unison_preset(project_id: str, track_id: str, request: UnisonPresetApplyRequest):
    project = get_project(project_id)
    try:
        preset = voice_library.get_unison_preset(request.preset_id)
        track = apply_unison_preset(project, track_id, preset, voice_library=voice_library)
        validate_project_editing_invariants(project)
    except Exception as exc:
        raise _unison_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"track": track.model_dump(mode="json"), "preset": preset.model_dump(mode="json")}


@app.get("/api/instrument-unison-presets")
def list_instrument_unison_presets():
    return [preset.model_dump(mode="json") for preset in instrument_library.list_presets()]


@app.post("/api/projects/{project_id}/tracks/{track_id}/instrument-unison/presets")
def save_track_instrument_unison_preset(project_id: str, track_id: str, request: InstrumentUnisonPresetSaveRequest):
    project = get_project(project_id)
    try:
        snapshot = instrument_unison_preset_snapshot(project, track_id)
        preset = instrument_library.save_preset(request.name, request.tags, snapshot["offset_ms"], snapshot["spread"], snapshot["layers"])
    except Exception as exc:
        raise _midi_clip_error(exc) from exc
    event_bus.publish("instrument_library", {"action": "instrument_unison_preset_saved", "preset": preset.model_dump(mode="json")})
    return preset.model_dump(mode="json")


@app.patch("/api/instrument-unison-presets/{preset_id}")
def patch_instrument_unison_preset(preset_id: str, request: InstrumentUnisonPresetPatchRequest):
    try:
        preset = instrument_library.update_preset(preset_id, request.name, request.tags)
    except Exception as exc:
        raise _midi_clip_error(exc) from exc
    event_bus.publish("instrument_library", {"action": "instrument_unison_preset_updated", "preset": preset.model_dump(mode="json")})
    return preset.model_dump(mode="json")


@app.delete("/api/instrument-unison-presets/{preset_id}")
def delete_instrument_unison_preset_endpoint(preset_id: str):
    try:
        preset = instrument_library.delete_preset(preset_id)
    except Exception as exc:
        raise _midi_clip_error(exc) from exc
    event_bus.publish("instrument_library", {"action": "instrument_unison_preset_deleted", "preset_id": preset_id})
    return {"ok": True, "deleted": preset.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/tracks/{track_id}/instrument-unison/apply-preset")
def apply_track_instrument_unison_preset(project_id: str, track_id: str, request: InstrumentUnisonPresetApplyRequest):
    project = get_project(project_id)
    try:
        preset = instrument_library.get_preset(request.preset_id)
        track = apply_instrument_unison_preset(project, track_id, preset)
    except Exception as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"track": track.model_dump(mode="json"), "preset": preset.model_dump(mode="json")}


def _midi_clip_error(exc: Exception):
    if isinstance(exc, KeyError):
        return HTTPException(404, str(exc))
    return HTTPException(422, str(exc))


@app.get("/api/instruments")
def read_instrument_catalog():
    availability = render_service.instrument_engine.availability_error()
    return {
        "backend": "midi-ddsp",
        "available": availability is None,
        "availability_error": availability,
        "truth_boundary": "Apache-2.0 MIDI-DDSP/URMP open neural instrument synthesis",
        "instruments": [
            {"name": name, "program": int(meta["program"]), "category": meta["category"]}
            for name, meta in sorted(AI_INSTRUMENTS.items())
        ],
    }


@app.post("/api/projects/{project_id}/ai-instrument-tracks")
def create_ai_instrument_track_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        track = create_ai_instrument_track(project, str(payload.get("instrument_name") or ""), payload.get("name"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "track": track.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/tracks/{track_id}/instrument-unison")
def configure_instrument_unison_endpoint(project_id: str, track_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        track = configure_instrument_unison(project, track_id, payload.get("enabled"), payload.get("offset_ms"), payload.get("spread"))
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "track": track.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/tracks/{track_id}/instrument-unison/layers")
def add_instrument_unison_layer_endpoint(project_id: str, track_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        layer = add_instrument_unison_layer(project, track_id, payload.get("instrument_name"), float(payload.get("gain", 1.0)))
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "layer": layer.model_dump(mode="json")}


@app.patch("/api/projects/{project_id}/tracks/{track_id}/instrument-unison/layers/{layer_id}")
def update_instrument_unison_layer_endpoint(project_id: str, track_id: str, layer_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        layer = update_instrument_unison_layer(project, track_id, layer_id, payload)
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "layer": layer.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/tracks/{track_id}/instrument-unison/layers/{layer_id}/duplicate")
def duplicate_instrument_unison_layer_endpoint(project_id: str, track_id: str, layer_id: str):
    project = get_project(project_id)
    try:
        layer = duplicate_instrument_unison_layer(project, track_id, layer_id)
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "layer": layer.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/tracks/{track_id}/instrument-unison/layers/{layer_id}/move")
def move_instrument_unison_layer_endpoint(project_id: str, track_id: str, layer_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        reorder_instrument_unison_layer(project, track_id, layer_id, int(payload.get("direction", 1)))
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json")}


@app.delete("/api/projects/{project_id}/tracks/{track_id}/instrument-unison/layers/{layer_id}")
def delete_instrument_unison_layer_endpoint(project_id: str, track_id: str, layer_id: str):
    project = get_project(project_id)
    try:
        delete_instrument_unison_layer(project, track_id, layer_id)
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "deleted": True}


@app.post("/api/projects/{project_id}/midi-tracks")
def create_midi_track_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        track = create_midi_track(project, str(payload.get("name") or "MIDI Track"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "track": track.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/midi-clips")
def create_midi_clip_endpoint(project_id: str, request: MidiClipCreateRequest):
    project = get_project(project_id)
    try:
        clip = create_midi_clip(project, request.track_id, request.start_ticks, request.duration_ticks or None, request.name)
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.patch("/api/projects/{project_id}/midi-clips/{clip_id}")
def patch_midi_clip_endpoint(project_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        clip = update_midi_clip(project, clip_id, payload)
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.put("/api/projects/{project_id}/midi-clips/{clip_id}/controllers/{controller_key}")
def replace_midi_clip_controller_curve_endpoint(
    project_id: str,
    clip_id: str,
    controller_key: str,
    request: MidiClipControllerCurveRequest,
):
    project = get_project(project_id)
    try:
        clip = replace_midi_clip_controller_curve(project, clip_id, controller_key, request.points)
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.put("/api/projects/{project_id}/midi-clips/{clip_id}/notes")
def replace_midi_clip_notes_endpoint(project_id: str, clip_id: str, request: MidiClipNotesRequest):
    project = get_project(project_id)
    try:
        clip = replace_midi_clip_notes(project, clip_id, request.notes)
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/midi-clips/{clip_id}/split")
def split_midi_clip_endpoint(project_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        first, second = split_midi_clip(project, clip_id, int(payload.get("split_ticks")))
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "first": first.model_dump(mode="json"), "second": second.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/midi-clips/{clip_id}/duplicate")
def duplicate_midi_clip_endpoint(project_id: str, clip_id: str):
    project = get_project(project_id)
    try:
        duplicate = duplicate_midi_clip(project, clip_id)
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": duplicate.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/midi-clips/{clip_id}/paste")
def paste_midi_clip_endpoint(project_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        clip, type_conversion = paste_midi_clip(
            project,
            clip_id,
            str(payload.get("target_track_id") or ""),
            int(payload.get("start_ticks")),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json"), "type_conversion": type_conversion}


@app.post("/api/projects/{project_id}/midi-clips/{clip_id}/move")
def move_midi_clip_endpoint(project_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        clip, type_conversion = move_midi_clip(
            project,
            clip_id,
            str(payload.get("target_track_id") or ""),
            int(payload.get("start_ticks")),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json"), "type_conversion": type_conversion}


@app.post("/api/projects/{project_id}/import-midi-clips")
async def import_midi_clips_endpoint(
    project_id: str,
    file: Annotated[UploadFile, File(...)],
    track_id: str = Form(""),
    start_ticks: int = Form(0),
):
    project = await asyncio.to_thread(get_project, project_id)
    suffix = Path(file.filename or "input.mid").suffix.lower() or ".mid"
    if suffix not in {".mid", ".midi"}:
        raise HTTPException(status_code=400, detail="MIDI import requires .mid or .midi")
    title = Path(file.filename or "Imported MIDI").stem
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes("score"))
    try:
        def _apply():
            imported = _import_midi_safe(tmp_path, title=title, general_midi=True)
            result = place_imported_midi_project(project, imported, track_id or None, start_ticks)
            store.save(project)
            return result

        result = await asyncio.to_thread(_apply)
    except HTTPException:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise _midi_clip_error(exc) from exc
    finally:
        tmp_path.unlink(missing_ok=True)
    publish_project(project)
    return {
        "project": project.model_dump(mode="json"),
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    }


@app.post("/api/projects/{project_id}/import-vocal-midi")
async def import_vocal_midi_endpoint(
    project_id: str,
    file: Annotated[UploadFile, File(...)],
    track_id: str = Form(""),
    start_ticks: int = Form(0),
    split_polyphony: bool = Form(False),
):
    project = await asyncio.to_thread(get_project, project_id)
    filename = file.filename or "input.mid"
    suffix = Path(filename).suffix.lower()
    if suffix not in {".mid", ".midi"}:
        raise HTTPException(status_code=400, detail="vocal MIDI drag import requires a .mid or .midi file")
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes("score"))
    try:
        def _apply():
            imported = _import_midi_safe(tmp_path, title=Path(filename).stem, split_polyphony=split_polyphony)
            result = place_imported_vocal_midi_project(project, imported, track_id or None, start_ticks)
            store.save(project)
            return result

        result = await asyncio.to_thread(_apply)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except HTTPException:
        raise
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        tmp_path.unlink(missing_ok=True)
    publish_project(project)
    return {
        "project": project.model_dump(mode="json"),
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "track_results": result["track_results"],
        "vocal_tracks_imported": result["vocal_tracks_imported"],
        "vocal_notes_imported": result["vocal_notes_imported"],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    }


@app.post("/api/projects/{project_id}/import-musicxml")
@app.post("/api/projects/{project_id}/import-vocal-musicxml", include_in_schema=False)
async def import_musicxml_arrangement_endpoint(
    project_id: str,
    file: Annotated[UploadFile, File(...)],
    track_id: str = Form(""),
    start_ticks: int = Form(0),
    lyric_verse: str = Form(""),
):
    project = await asyncio.to_thread(get_project, project_id)
    filename = file.filename or "input.musicxml"
    suffix = Path(filename).suffix.lower()
    if suffix not in {".musicxml", ".xml", ".mxl"}:
        raise HTTPException(status_code=400, detail="MusicXML arrangement drag import requires a .musicxml, .xml, or .mxl file")
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes("score"))
    try:
        def _apply():
            try:
                imported = import_musicxml(tmp_path, title=Path(filename).stem, lyric_verse=lyric_verse or None)
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                raise HTTPException(422, str(exc)) from exc
            result = place_imported_musicxml_project(project, imported, track_id or None, start_ticks)
            store.save(project)
            return result

        result = await asyncio.to_thread(_apply)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except HTTPException:
        raise
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        tmp_path.unlink(missing_ok=True)
    publish_project(project)
    return {
        "project": project.model_dump(mode="json"),
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "track_results": result["track_results"],
        "vocal_tracks_imported": result["vocal_tracks_imported"],
        "vocal_notes_imported": result["vocal_notes_imported"],
        "instrumental_parts_imported": result["instrumental_parts_imported"],
        "instrumental_tracks_imported": result["instrumental_tracks_imported"],
        "instrumental_clips_imported": result["instrumental_clips_imported"],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    }


def parse_arrangement_score_file(path: Path, filename: str, split_polyphony: bool = False) -> tuple[str, Project]:
    suffix = Path(filename).suffix.lower()
    title = Path(filename).stem
    if suffix in {".mid", ".midi"}:
        return "midi", _import_midi_safe(path, title=title, split_polyphony=split_polyphony)
    if suffix in {".musicxml", ".xml", ".mxl"}:
        return "musicxml", import_musicxml(path, title=title)
    if suffix == ".ufdata":
        return "ufdata", import_ufdata(path, title=title)
    raise ValueError("score file batch supports only .mid/.midi/.musicxml/.xml/.mxl/.ufdata files")


@app.post("/api/projects/{project_id}/import-score-files")
async def import_score_files_endpoint(
    project_id: str,
    files: Annotated[list[UploadFile], File(...)],
    track_id: str = Form(""),
    start_ticks: int = Form(0),
    split_polyphony: bool = Form(False),
):
    project = await asyncio.to_thread(get_project, project_id)
    if len(files) < 2:
        raise HTTPException(status_code=400, detail="multi-file score import requires at least two score files")
    temp_paths: list[Path] = []
    try:
        try:
            max_score_bytes = _max_upload_bytes("score")
            remaining_bytes = max_score_bytes
            filenames = [upload.filename or "input.mid" for upload in files]
            for index, (upload, filename) in enumerate(zip(files, filenames, strict=False)):
                suffix = Path(filename).suffix.lower()
                if suffix not in {".mid", ".midi", ".musicxml", ".xml", ".mxl", ".ufdata"}:
                    raise ValueError("score file batch supports only .mid/.midi/.musicxml/.xml/.mxl/.ufdata files")
                tmp_path = await _stream_upload_to_tempfile(upload, suffix=suffix, max_bytes=remaining_bytes)
                temp_paths.append(tmp_path)
                remaining_bytes -= tmp_path.stat().st_size
                if remaining_bytes <= 0 and index + 1 < len(files):
                    raise HTTPException(413, "uploaded score files exceed total size limit")

            def _apply_score_batch():
                imported_items = [
                    parse_arrangement_score_file(path, filename, split_polyphony)
                    for path, filename in zip(temp_paths, filenames, strict=False)
                ]
                result = place_imported_score_file_batch(project, imported_items, track_id or None, start_ticks)
                store.save(project)
                return result

            result = await asyncio.to_thread(_apply_score_batch)
        except HTTPException:
            raise
        except (EOFError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
    finally:
        for path in temp_paths:
            path.unlink(missing_ok=True)
    publish_project(project)
    return {
        "project": project.model_dump(mode="json"),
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
    }


@app.post("/api/projects/{project_id}/import-vocal-ufdata")
async def import_vocal_ufdata_endpoint(
    project_id: str,
    file: Annotated[UploadFile, File(...)],
    track_id: str = Form(""),
    start_ticks: int = Form(0),
):
    project = await asyncio.to_thread(get_project, project_id)
    filename = file.filename or "input.ufdata"
    suffix = Path(filename).suffix.lower()
    if suffix != ".ufdata":
        raise HTTPException(status_code=400, detail="vocal Ufdata drag import requires a .ufdata file")
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes("score"))
    try:
        def _apply():
            try:
                imported = import_ufdata(tmp_path, title=Path(filename).stem)
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                raise HTTPException(422, str(exc)) from exc
            result = place_imported_vocal_midi_project(project, imported, track_id or None, start_ticks, source_format="Ufdata")
            store.save(project)
            return result

        result = await asyncio.to_thread(_apply)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except HTTPException:
        raise
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        tmp_path.unlink(missing_ok=True)
    publish_project(project)
    return {
        "project": project.model_dump(mode="json"),
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "track_results": result["track_results"],
        "vocal_tracks_imported": result["vocal_tracks_imported"],
        "vocal_notes_imported": result["vocal_notes_imported"],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    }


@app.post("/api/projects/{project_id}/clips/range/delete")
def delete_clip_time_range_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = delete_clip_time_range_operation(project, int(payload.get("start_ticks")), int(payload.get("end_ticks")))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/clips/range/disabled")
def set_clip_time_range_disabled_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = set_clip_time_range_disabled_operation(project, int(payload.get("start_ticks")), int(payload.get("end_ticks")), bool(payload.get("disabled", True)))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/clips/range/move")
def move_clip_time_range_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = move_clip_time_range_operation(project, int(payload.get("start_ticks")), int(payload.get("end_ticks")), int(payload.get("delta_ticks")))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/arrangement-range/move")
def move_arrangement_range_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        media_ids_raw = payload.get("media_track_ids") or []
        vocal_ids_raw = payload.get("vocal_track_ids") or []
        if not isinstance(media_ids_raw, list) or not isinstance(vocal_ids_raw, list):
            raise ValueError("media_track_ids and vocal_track_ids must be arrays")
        result = move_arrangement_time_range(
            project,
            [str(item) for item in media_ids_raw],
            [str(item) for item in vocal_ids_raw],
            int(payload.get("start_ticks")),
            int(payload.get("end_ticks")),
            int(payload.get("delta_ticks")),
            int(payload.get("track_delta") or 0),
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}



@app.post("/api/projects/{project_id}/arrangement-range/duplicate")
def duplicate_arrangement_range_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        media_ids_raw = payload.get("media_track_ids") or []
        vocal_ids_raw = payload.get("vocal_track_ids") or []
        if not isinstance(media_ids_raw, list) or not isinstance(vocal_ids_raw, list):
            raise ValueError("media_track_ids and vocal_track_ids must be arrays")
        result = duplicate_arrangement_time_range(
            project,
            [str(item) for item in media_ids_raw],
            [str(item) for item in vocal_ids_raw],
            int(payload.get("start_ticks")),
            int(payload.get("end_ticks")),
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/arrangement-range/paste")
def paste_arrangement_range_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        audio_items = payload.get("audio_items") or []
        midi_items = payload.get("midi_items") or []
        vocal_items = payload.get("vocal_items") or []
        if not isinstance(audio_items, list) or not isinstance(midi_items, list) or not isinstance(vocal_items, list):
            raise ValueError("audio_items, midi_items, and vocal_items must be arrays")
        result = paste_arrangement_time_range(project, audio_items, midi_items, vocal_items, int(payload.get("cursor_ticks")))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/clips/range/split")
def split_clip_time_range_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = split_clip_time_range_operation(project, int(payload.get("start_ticks")), int(payload.get("end_ticks")))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-range/copy")
def copy_vocal_range_endpoint(project_id: str, track_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        notes = copy_vocal_note_range(project, track_id, int(payload.get("start_ticks")), int(payload.get("end_ticks")), zero_based=True)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"notes": [note.model_dump(mode="json") for note in notes], "count": len(notes)}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-range/split")
def split_vocal_range_endpoint(project_id: str, track_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = split_vocal_note_range(project, track_id, int(payload.get("start_ticks")), int(payload.get("end_ticks")))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-clips/{clip_id}/disabled")
def set_vocal_clip_disabled_endpoint(project_id: str, track_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = set_vocal_clip_disabled(project, track_id, clip_id, bool(payload.get("disabled")))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-clips/{clip_id}/copy")
def copy_vocal_clip_endpoint(project_id: str, track_id: str, clip_id: str):
    project = get_project(project_id)
    try:
        return copy_vocal_clip(project, track_id, clip_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-clips/paste")
def paste_vocal_clip_endpoint(project_id: str, track_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = paste_vocal_clip(project, track_id, payload.get("clipboard"), int(payload.get("start_ticks")))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-clips/{clip_id}/duplicate")
def duplicate_vocal_clip_endpoint(project_id: str, track_id: str, clip_id: str, payload: dict[str, Any] | None = None):
    project = get_project(project_id)
    payload = payload or {}
    try:
        result = duplicate_vocal_clip(project, track_id, clip_id, payload.get("start_ticks"))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.delete("/api/projects/{project_id}/tracks/{track_id}/vocal-clips/{clip_id}")
def delete_vocal_clip_endpoint(project_id: str, track_id: str, clip_id: str):
    project = get_project(project_id)
    try:
        result = delete_vocal_clip(project, track_id, clip_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-clips/{clip_id}/resize")
def resize_vocal_clip_endpoint(project_id: str, track_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = resize_vocal_clip(project, track_id, clip_id, int(payload.get("start_ticks")), int(payload.get("end_ticks")))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-clips/{clip_id}/split")
def split_vocal_clip_endpoint(project_id: str, track_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = split_vocal_clip_at(project, track_id, clip_id, int(payload.get("split_ticks")))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-range/delete")
def delete_vocal_range_endpoint(project_id: str, track_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = delete_vocal_note_range(project, track_id, int(payload.get("start_ticks")), int(payload.get("end_ticks")))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-range/move")
def move_vocal_range_endpoint(project_id: str, track_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        result = move_vocal_note_range(project, track_id, int(payload.get("start_ticks")), int(payload.get("end_ticks")), int(payload.get("delta_ticks")))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/vocal-ranges/move")
def move_vocal_ranges_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        track_ids = [str(item) for item in payload.get("track_ids") or []]
        result = move_vocal_note_ranges(project, track_ids, int(payload.get("start_ticks")), int(payload.get("end_ticks")), int(payload.get("delta_ticks")), int(payload.get("track_delta") or 0))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-notes/paste")
def paste_vocal_notes_endpoint(project_id: str, track_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        notes = coerce_vocal_paste_notes(payload.get("notes") or [])
        pasted = paste_vocal_notes(project, track_id, notes, int(payload.get("start_ticks")))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "notes": [note.model_dump(mode="json") for note in pasted], "count": len(pasted)}


@app.post("/api/projects/{project_id}/vocal-notes/paste-multi")
def paste_vocal_note_ranges_endpoint(project_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        raw_operations = payload.get("operations")
        if not isinstance(raw_operations, list):
            raise ValueError("operations must be an array")
        operations = []
        for item in raw_operations:
            if not isinstance(item, dict):
                raise ValueError("each multi-vocal paste operation must be an object")
            operations.append(item)
        result = paste_vocal_note_ranges(project, operations)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), **result}


@app.post("/api/projects/{project_id}/clips/{clip_id}/color")
def set_clip_color_endpoint(project_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        kind, clip = set_clip_color_operation(project, clip_id, payload.get("color"))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "kind": kind, "clip": clip.model_dump(mode="json")}


@app.delete("/api/projects/{project_id}/midi-clips/{clip_id}")
def delete_midi_clip_endpoint(project_id: str, clip_id: str):
    project = get_project(project_id)
    try:
        deleted = delete_midi_clip(project, clip_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "deleted": deleted}


def _chord_error(exc: Exception):
    if isinstance(exc, KeyError):
        return HTTPException(404, str(exc))
    return HTTPException(422, str(exc))


@app.patch("/api/projects/{project_id}/chord-track")
def patch_chord_track(project_id: str, request: ChordTrackConfigRequest):
    project = get_project(project_id)
    try:
        state = configure_chord_track(project, request.visible, request.mute, request.volume)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "chord_track": state.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/chord-track/clips")
def create_chord_clip_endpoint(project_id: str, request: ChordClipCreateRequest):
    project = get_project(project_id)
    try:
        clip = create_default_chord_clip(project, request.start_ticks)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.patch("/api/projects/{project_id}/chord-track/clips/{clip_id}")
def patch_chord_clip_endpoint(project_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        if "duration_ticks" in payload:
            clip = resize_chord_clip(project, clip_id, int(payload["duration_ticks"]))
        elif "loop_count" in payload:
            clip = set_chord_clip_loops(project, clip_id, int(payload["loop_count"]))
        else:
            raise ValueError("chord clip patch requires duration_ticks or loop_count")
    except (KeyError, TypeError, ValueError) as exc:
        raise _chord_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/chord-track/clips/{clip_id}/move")
def move_chord_clip_endpoint(project_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        clip = move_chord_clip(project, clip_id, int(payload.get("start_ticks")))
    except (KeyError, TypeError, ValueError) as exc:
        raise _chord_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/chord-track/clips/{clip_id}/duplicate")
def duplicate_chord_clip_endpoint(project_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        raw_start = payload.get("start_ticks")
        clip = duplicate_chord_clip(project, clip_id, None if raw_start is None else int(raw_start))
    except (KeyError, TypeError, ValueError) as exc:
        raise _chord_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


@app.delete("/api/projects/{project_id}/chord-track/clips/{clip_id}")
def delete_chord_clip_endpoint(project_id: str, clip_id: str):
    project = get_project(project_id)
    try:
        delete_chord_clip(project, clip_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "deleted": True}


@app.post("/api/projects/{project_id}/chord-track/clips/{clip_id}/chords")
def insert_chord_endpoint(project_id: str, clip_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        chord = insert_chord_after(project, clip_id, payload.get("after_chord_id"))
    except (KeyError, TypeError, ValueError) as exc:
        raise _chord_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "chord": chord.model_dump(mode="json")}


@app.patch("/api/projects/{project_id}/chord-track/clips/{clip_id}/chords/{chord_id}")
def patch_chord_endpoint(project_id: str, clip_id: str, chord_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        if "duration_ticks" in payload:
            chord = resize_chord_event(project, clip_id, chord_id, int(payload["duration_ticks"]))
        else:
            chord = update_chord_event(project, clip_id, chord_id, payload.get("root"), payload.get("quality"), payload.get("bass_pc") if "bass_pc" in payload else ...)
    except (KeyError, TypeError, ValueError) as exc:
        raise _chord_error(exc) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "chord": chord.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/tracks/{track_id}/vocal-doubles")
def vocal_doubles(project_id: str, track_id: str, request: VocalDoublesRequest):
    project = get_project(project_id)
    try:
        created = create_vocal_doubles(project, track_id, request.count, request.similarity, request.randomize_user_pitch, request.seed)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "tracks": [track.model_dump(mode="json") for track in created]}


@app.get("/api/pronunciation-candidates")
def get_pronunciation_candidates(lyric: str, language: str):
    try:
        return {"candidates": pronunciation_candidates(lyric, language)}
    except PronunciationError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/tracks/{track_id}/notes/{note_id}/pronunciation")
def apply_note_pronunciation(project_id: str, track_id: str, note_id: str, request: PronunciationApplyRequest):
    project = get_project(project_id)
    try:
        note = apply_pronunciation_override(project, track_id, note_id, request.syllable)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (PronunciationError, PhonemeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    validate_project_editing_invariants(project)
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "note": pronunciation_payload(note)}


@app.delete("/api/projects/{project_id}/tracks/{track_id}/notes/{note_id}/pronunciation")
def reset_note_pronunciation(project_id: str, track_id: str, note_id: str):
    project = get_project(project_id)
    try:
        note = reset_pronunciation_override(project, track_id, note_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    validate_project_editing_invariants(project)
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "note": pronunciation_payload(note)}


@app.get("/api/harmony-modes")
def list_harmony_modes():
    return harmony_catalog()


@app.post("/api/projects/{project_id}/tracks/{track_id}/harmony")
def generate_harmony(project_id: str, track_id: str, request: HarmonyGenerateRequest):
    project = get_project(project_id)
    try:
        harmony = create_harmony_track(project, track_id, request.mode, request.delay_ticks, request.volume, request.scale_root, request.scale_type, request.name)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "tracks": [harmony.model_dump(mode="json")]}


def _assign_created_note_clip(track: Track, note: Note, ppq: int) -> None:
    """Attach one manually created note to the containing/adjacent durable vocal clip.

    REST note creation is incremental: each POST is saved before the next note exists.
    Without this editing-time assignment the compatibility migration sees each new note
    as an isolated legacy orphan and mints one clip per note, turning a normal phrase
    into many independent neural renders. Manual creation follows the same contiguous/
    near-contiguous grouping heuristic as migration, while deliberate split/paste clip
    ownership remains unchanged because those paths pass explicit clip membership.
    """
    if track.type != TrackType.VOCAL or note.clip_id:
        return
    clips = sorted(track.vocal_clips or [], key=lambda clip: (clip.start_ticks, clip.id))
    containing = [clip for clip in clips if clip.start_ticks <= note.start_ticks < clip.end_ticks]
    if containing:
        note.clip_id = containing[-1].id
        return
    max_gap = ppq * 2
    candidates: list[tuple[int, int, str]] = []
    for clip in clips:
        if note.end_ticks <= clip.start_ticks:
            gap = clip.start_ticks - note.end_ticks
            direction = 1
        elif note.start_ticks >= clip.end_ticks:
            gap = note.start_ticks - clip.end_ticks
            direction = 0
        else:
            continue
        if 0 <= gap <= max_gap:
            candidates.append((gap, direction, clip.id))
    if candidates:
        candidates.sort()
        note.clip_id = candidates[0][2]


@app.post("/api/projects/{project_id}/tracks/{track_id}/notes")
def create_note(project_id: str, track_id: str, request: NoteRequest):
    project = get_project(project_id)
    try:
        track = project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    if track.type != TrackType.VOCAL:
        raise HTTPException(
            422,
            f"vocal notes can only be added to vocal tracks, not '{track.type.value}' tracks",
        )
    try:
        note = Note(**request.model_dump())
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    _assign_created_note_clip(track, note, project.ppq)
    note = track.add_note(note)
    validate_project_editing_invariants(project)
    store.save(project)
    publish_project(project)
    return note.model_dump(mode="json")


@app.patch("/api/projects/{project_id}/tracks/{track_id}/notes/{note_id}")
def update_note(project_id: str, track_id: str, note_id: str, payload: dict[str, Any]):
    project = get_project(project_id)
    try:
        project.track(track_id).note(note_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    try:
        updated = editing_update_note(project, track_id, note_id, payload)
        validate_project_editing_invariants(project)
    except (PhonemeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return updated.model_dump(mode="json")


@app.post("/api/projects/{project_id}/editing/ripple-delete-range")
def ripple_delete_range(project_id: str, request: RippleDeleteRangeRequest):
    project = get_project(project_id)
    try:
        result = ripple_delete_time_range(project, request.start_ticks, request.end_ticks)
    except (ValueError, PhonemeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return result


@app.post("/api/projects/{project_id}/tracks/{track_id}/notes/{note_id}/split")
def split_note(project_id: str, track_id: str, note_id: str, request: SplitNoteRequest):
    project = get_project(project_id)
    try:
        first, second = split_note_operation(project, track_id, note_id, request.split_ticks)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"first": first.model_dump(mode="json"), "second": second.model_dump(mode="json"), "project": project.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/tracks/{track_id}/notes/{note_id}/melisma")
def insert_melisma(project_id: str, track_id: str, note_id: str, request: MelismaticNoteRequest):
    project = get_project(project_id)
    try:
        melisma, notes = insert_melismatic_note(project, track_id, note_id, request.start_ticks, request.duration_ticks, request.pitch)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return {"melisma": melisma.model_dump(mode="json"), "notes": [note.model_dump(mode="json") for note in notes], "project": project.model_dump(mode="json")}


@app.post("/api/projects/{project_id}/tracks/{track_id}/notes/merge")
def merge_notes(project_id: str, track_id: str, request: MergeNotesRequest):
    project = get_project(project_id)
    try:
        merged = merge_notes_operation(project, track_id, request.note_ids)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    store.save(project)
    publish_project(project)
    return merged.model_dump(mode="json")


@app.delete("/api/projects/{project_id}/tracks/{track_id}/notes/{note_id}")
def delete_note(project_id: str, track_id: str, note_id: str):
    project = get_project(project_id)
    try:
        track = project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    if not track.delete_note(note_id):
        raise HTTPException(404, "note not found")
    store.save(project)
    publish_project(project)
    return {"ok": True}


@app.post("/api/phonemes/time")
def time_manual_phonemes(request: PhonemeTimingRequest):
    try:
        tokens = tokens_from_symbols(request.symbols)
        return [item.model_dump(mode="json") for item in timed_phonemes(tokens, request.duration_ms)]
    except PhonemeError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/tracks/{track_id}/independent-vocal-mix")
def materialize_independent_vocal_mix(project_id: str, track_id: str, payload: Project | None = None):
    """Materialize the exact clip-independent vocal arrangement mix for playback/export.

    The browser may pass its current project snapshot so a just-edited breath does not
    depend on the debounced project save having landed first. The snapshot is used only
    for validation/cache identity; it is not persisted by this endpoint.
    """
    stored = get_project(project_id)
    project = payload or stored
    if project.id != stored.id:
        raise HTTPException(422, "independent vocal mix project snapshot id does not match the URL")
    try:
        track = project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    if track.type != TrackType.VOCAL:
        raise HTTPException(404, "independent vocal mix is not available")
    try:
        mix = build_independent_vocal_mix(project, track, render_service._project_dir(stored.id) / "vocal_independent_mixes")
    except RuntimeError as exc:
        raise HTTPException(422, str(exc)) from exc
    if mix is None:
        raise HTTPException(409, "fresh independent vocal clip mix is unavailable; render the current vocal clips")
    return {"path": str(mix)}


@app.get("/api/projects/{project_id}/tracks/{track_id}/rendered-f0")
def rendered_f0(project_id: str, track_id: str):
    """Return extracted F0 for a fresh vocal render so pitch tools can inspect real output."""
    project = get_project(project_id)
    try:
        track = project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    try:
        return rendered_f0_payload(project, track, render_service.render_root / project_id / "vocal_independent_mixes")
    except RenderedF0NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except RenderedF0Stale as exc:
        raise HTTPException(409, str(exc)) from exc
    except RenderedF0CacheError as exc:
        raise HTTPException(500, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/tracks/{track_id}/predict-pitch")
async def predict_vocal_pitch(project_id: str, track_id: str, request: DiffSingerPredictPitchRequest):
    """Run DiffSinger linguistic + dur + pitch ONNX predictors without full acoustic rendering."""
    project = await asyncio.to_thread(get_project, project_id)
    try:
        project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    try:
        return await asyncio.to_thread(
            render_service.predict_vocal_ai_pitch,
            project_id,
            track_id,
            voicebank_id=request.voicebank_id,
            steps=request.steps,
            start_ticks=request.start_ticks,
            end_ticks=request.end_ticks,
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except VRAMBusyError as exc:
        raise HTTPException(503, str(exc), headers={"Retry-After": "5"}) from exc
    except (ValueError, PhonemeError, EngineUnavailable) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/tracks/{track_id}/bake-predicted-pitch")
async def bake_vocal_predicted_pitch(project_id: str, track_id: str, request: DiffSingerBakePitchRequest):
    """Bake DiffSinger AI predicted pitch curve into editable pitch_cents points."""
    project = await asyncio.to_thread(get_project, project_id)
    try:
        project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    try:
        return await asyncio.to_thread(
            render_service.bake_predicted_pitch,
            project_id,
            track_id,
            voicebank_id=request.voicebank_id,
            steps=request.steps,
            start_ticks=request.start_ticks,
            end_ticks=request.end_ticks,
            sample_step_ms=request.sample_step_ms,
            recalculate=request.recalculate,
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except VRAMBusyError as exc:
        raise HTTPException(503, str(exc), headers={"Retry-After": "5"}) from exc
    except (ValueError, PhonemeError, EngineUnavailable) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/projects/{project_id}/tracks/{track_id}/predicted-f0")
def get_predicted_f0(project_id: str, track_id: str, optional: bool = False):
    """Return the latest DiffSinger AI predicted pitch curve and phoneme durations for a track."""
    project = get_project(project_id)
    try:
        return render_service.predicted_f0_payload(project.id, track_id)
    except KeyError as exc:
        if optional:
            return None
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/projects/{project_id}/tracks/{track_id}/diffsinger/voice-mix")
def set_track_diffsinger_voice_mix(project_id: str, track_id: str, request: DiffSingerVoiceMixRequest):
    """Configure weighted spk_embed VoiceMix for a multi-speaker DiffSinger vocal track."""
    try:
        track = render_service.set_diffsinger_voice_mix(project_id, track_id, request.speaker_mix)
        return track.model_dump(mode="json")
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, EngineUnavailable) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/tracks/{track_id}/apply-predicted-phonemes")
async def apply_track_predicted_phonemes(project_id: str, track_id: str, request: DiffSingerPredictPitchRequest):
    """Populate Note.phonemes with predicted DiffSinger phoneme onsets & durations for boundary editing."""
    project = await asyncio.to_thread(get_project, project_id)
    try:
        project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    try:
        return await asyncio.to_thread(
            render_service.apply_predicted_phonemes,
            project_id,
            track_id,
            voicebank_id=request.voicebank_id,
            steps=request.steps,
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except VRAMBusyError as exc:
        raise HTTPException(503, str(exc), headers={"Retry-After": "5"}) from exc
    except (ValueError, PhonemeError, EngineUnavailable) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/tracks/{track_id}/notes/{note_id}/phoneme-timings")
def update_note_phoneme_timings_endpoint(
    project_id: str,
    track_id: str,
    note_id: str,
    request: NotePhonemeTimingsRequest,
):
    """Update per-phoneme start/duration boundaries on a vocal note and lock them for DiffSinger."""
    try:
        note = render_service.update_note_phoneme_timings(
            project_id,
            track_id,
            note_id,
            [item.model_dump(mode="python") for item in request.timings],
            lock=request.lock,
        )
        return note.model_dump(mode="json")
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def _create_and_enqueue_job(project_id: str, mode: RenderMode, *args, **kwargs) -> dict[str, Any]:
    """Run synchronous job creation & disk persistence off the FastAPI event loop."""
    try:
        project_id = safe_project_id(project_id)
    except ValueError as exc:
        raise HTTPException(400, "Invalid project id") from exc
    async with async_project_mutation_lock(store, project_id):
        project = await asyncio.to_thread(get_project, project_id)
        if mode in {RenderMode.SVS_SCORE, RenderMode.INSTRUMENT_RENDER} and args:
            track_arg = str(args[0] or "")
            try:
                target_track = project.track(track_arg)
            except KeyError as exc:
                raise HTTPException(404, f"track not found: {track_arg}") from exc
            if target_track.frozen is not None:
                raise HTTPException(409, f'track "{target_track.name}" is frozen; unfreeze it before rendering')
        for key in ("source_audio", "reference_voice"):
            raw_path = kwargs.get(key)
            if isinstance(raw_path, str) and raw_path.startswith("/uploads/"):
                rel_name = Path(urllib.parse.unquote(raw_path[len("/uploads/"):])).name
                resolved_upload = (UPLOADS / rel_name).resolve()
                if resolved_upload.parent == UPLOADS.resolve() and resolved_upload.is_file():
                    kwargs[key] = str(resolved_upload)
        if is_remote_mode():
            existing_paths = _collect_project_media_paths(project)
            for key in ("source_audio", "reference_voice"):
                raw_path = kwargs.get(key)
                if raw_path and str(raw_path) not in existing_paths and not _is_allowed_workspace_media_path(str(raw_path)):
                    raise HTTPException(
                        403,
                        f"{key} outside workspace data directory is not allowed in remote mode",
                    )
        try:
            job = await asyncio.to_thread(render_service.create_job, project_id, mode, *args, **kwargs)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    render_service.enqueue_job(job.id)
    return job.model_dump(mode="json")


@app.post("/api/projects/{project_id}/render/vocal")
async def render_vocal(project_id: str, request: RenderRequest):
    if not request.track_id:
        raise HTTPException(400, "track_id is required")
    return await _create_and_enqueue_job(project_id, RenderMode.SVS_SCORE, request.track_id, lyrics=request.lyrics, cover_strength=request.cover_strength, repaint_strength=request.repaint_strength)


@app.post("/api/projects/{project_id}/render/instrument")
async def render_instrument(project_id: str, request: RenderRequest):
    if not request.track_id:
        raise HTTPException(400, "track_id is required")
    return await _create_and_enqueue_job(project_id, RenderMode.INSTRUMENT_RENDER, request.track_id, lyrics=request.lyrics, cover_strength=request.cover_strength, repaint_strength=request.repaint_strength)


@app.post("/api/projects/{project_id}/render/vocal2bgm")
async def render_vocal2bgm(project_id: str, request: RenderRequest):
    return await _create_and_enqueue_job(project_id, RenderMode.VOCAL2BGM, request.track_id, source_audio=request.source_audio, caption=request.caption, lyrics=request.lyrics, clip_id=request.clip_id, music_track_classes=request.music_track_classes, cover_strength=request.cover_strength, repaint_strength=request.repaint_strength)


@app.post("/api/projects/{project_id}/render/instrument-layer")
async def render_instrument_layer(project_id: str, request: RenderRequest):
    return await _create_and_enqueue_job(project_id, RenderMode.INSTRUMENT_LAYER, request.track_id, source_audio=request.source_audio, caption=request.caption, lyrics=request.lyrics, start_s=request.start_s, end_s=request.end_s, clip_id=request.clip_id, music_track=request.music_track, cover_strength=request.cover_strength, repaint_strength=request.repaint_strength)


@app.post("/api/projects/{project_id}/render/add-layer/candidates")
async def render_add_layer_candidates(project_id: str, request: AddLayerCandidatesRequest):
    await asyncio.to_thread(get_project, project_id)
    try:
        jobs = await render_service.create_add_layer_candidate_jobs_async(
            project_id,
            request.layer_type,
            request.caption,
            float(request.start_s),
            float(request.end_s),
            bool(request.use_full_project_context),
            int(request.candidate_count),
            request.lyrics,
            request.custom_instrument,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    for job in jobs:
        render_service.enqueue_job(job.id)
    return {
        "candidate_group_id": jobs[0].candidate_group_id if jobs else "",
        "jobs": [job.model_dump(mode="json") for job in jobs],
    }


@app.post("/api/projects/{project_id}/render/add-layer/{job_id}/commit")
async def commit_add_layer_candidate(project_id: str, job_id: str):
    await asyncio.to_thread(get_project, project_id)
    job = render_service.get_job_snapshot(job_id)
    if job is None or job.project_id != project_id:
        raise HTTPException(404, f"render job not found: {job_id}")
    try:
        result = await asyncio.to_thread(render_service.commit_add_layer_candidate, job_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "job": result["job"].model_dump(mode="json"),
        "track": result["track"].model_dump(mode="json"),
        "clip": result["clip"].model_dump(mode="json"),
        "already_committed": bool(result["already_committed"]),
    }


@app.post("/api/projects/{project_id}/render/extract-stem")
async def render_extract_stem(project_id: str, request: RenderRequest):
    return await _create_and_enqueue_job(project_id, RenderMode.EXTRACT_STEM, request.track_id, source_audio=request.source_audio, caption=request.caption, lyrics=request.lyrics, clip_id=request.clip_id, music_track=request.music_track, cover_strength=request.cover_strength, repaint_strength=request.repaint_strength)


@app.post("/api/projects/{project_id}/render/cover")
async def render_cover(project_id: str, request: RenderRequest):
    return await _create_and_enqueue_job(project_id, RenderMode.COVER, request.track_id, source_audio=request.source_audio, caption=request.caption, lyrics=request.lyrics, clip_id=request.clip_id, cover_strength=request.cover_strength, repaint_strength=request.repaint_strength, music_backend=request.music_backend)


@app.post("/api/projects/{project_id}/render/music-enhance")
async def render_music_enhance(project_id: str, request: RenderRequest):
    await asyncio.to_thread(get_project, project_id)
    if request.start_s is None or request.end_s is None:
        raise HTTPException(422, "music enhancement requires start_s and end_s")
    if request.repaint_strength is not None:
        raise HTTPException(422, "repaint_strength applies only to ACE-Step repaint jobs")
    try:
        job = await render_service.create_music_enhancement_job_async(project_id, float(request.start_s), float(request.end_s), request.caption, request.lyrics, request.cover_strength, request.key_override, music_backend=request.music_backend)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    render_service.enqueue_job(job.id)
    return job.model_dump(mode="json")


@app.post("/api/projects/{project_id}/render/music-enhance/analyze")
async def analyze_music_enhancement(project_id: str, request: RenderRequest):
    """Read-only preview of the exact BPM/key conditioning generation would inject."""
    await asyncio.to_thread(get_project, project_id)
    if request.start_s is None or request.end_s is None:
        raise HTTPException(422, "music enhancement analysis requires start_s and end_s")
    try:
        analysis = await asyncio.to_thread(render_service.analyze_music_enhancement_selection, project_id, float(request.start_s), float(request.end_s))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return analysis


@app.post("/api/projects/{project_id}/render/music-enhance/{job_id}/commit")
async def commit_music_enhancement(project_id: str, job_id: str, payload: dict[str, Any] | None = None):
    await asyncio.to_thread(get_project, project_id)
    job = render_service.get_job_snapshot(job_id)
    if job is None or job.project_id != project_id:
        raise HTTPException(404, f"render job not found: {job_id}")
    placement = str((payload or {}).get("placement") or "new_track")
    try:
        result = await asyncio.to_thread(render_service.commit_enhancement, job_id, placement)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "job": result["job"].model_dump(mode="json"),
        "track": result["track"].model_dump(mode="json"),
        "clip": result["clip"].model_dump(mode="json"),
        "already_committed": bool(result["already_committed"]),
        "replacement": result.get("replacement"),
    }


@app.post("/api/projects/{project_id}/render/sound-generate")
async def render_sound_generate(project_id: str, request: RenderRequest):
    if request.start_s is None or request.end_s is None:
        raise HTTPException(422, "sound generation requires start_s and end_s")
    return await _create_and_enqueue_job(
        project_id,
        RenderMode.SOUND_GENERATE,
        source_audio=request.source_audio,
        caption=request.caption,
        start_s=float(request.start_s),
        end_s=float(request.end_s),
        sound_pitch_shift=request.sound_pitch_shift,
        sound_loudness=request.sound_loudness,
        sound_loop_ready=request.sound_loop_ready,
        sound_loop_crossfade_ms=request.sound_loop_crossfade_ms,
    )


@app.get("/api/projects/{project_id}/sound-pool")
def list_sound_pool(project_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    from bdf_studio.core.sound_pool import load_pool_index, pool_root
    entries = sorted(load_pool_index(pool_root(DATA, project.id)), key=lambda entry: float(entry.get("created_at") or 0.0), reverse=True)
    return {"entries": entries}


class SoundPoolRenameRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    name: str


@app.post("/api/projects/{project_id}/sound-pool/{entry_id}/rename")
def rename_sound_pool_entry(project_id: str, entry_id: str, payload: SoundPoolRenameRequest) -> dict[str, Any]:
    project = get_project(project_id)
    from bdf_studio.core.sound_pool import pool_root, rename_pool_entry
    try:
        entry = rename_pool_entry(pool_root(DATA, project.id), entry_id, payload.name)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_sound_pool_update(project.id, "renamed", entry)
    return {"entry": entry}


@app.delete("/api/projects/{project_id}/sound-pool/{entry_id}")
def delete_sound_pool_entry_endpoint(project_id: str, entry_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    from bdf_studio.core.sound_pool import delete_pool_entry, pool_root
    try:
        delete_pool_entry(pool_root(DATA, project.id), entry_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    publish_sound_pool_update(project.id, "deleted", entry_id=entry_id)
    return {"deleted": True}


@app.get("/api/projects/{project_id}/sound-pool/{entry_id}/audio")
def sound_pool_entry_audio(project_id: str, entry_id: str) -> FileResponse:
    project = get_project(project_id)
    from bdf_studio.core.sound_pool import pool_root, resolve_pool_audio
    try:
        path = resolve_pool_audio(pool_root(DATA, project.id), entry_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    return FileResponse(str(path), media_type="audio/wav", filename=path.name)


class SoundPoolPlaceRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    arrangement_start_ticks: int
    track_id: str | None = None


@app.post("/api/projects/{project_id}/sound-pool/{entry_id}/place")
def place_sound_pool_entry(project_id: str, entry_id: str, payload: SoundPoolPlaceRequest) -> dict[str, Any]:
    """Reuse one pool entry as a real arrangement clip without regeneration.

    The immutable pool audio is copied into the durable media library — exactly like
    an external audio import — so later pool deletion can never orphan placed clips.
    """
    project = get_project(project_id)
    from bdf_studio.core.sound_pool import place_pool_entry_in_project
    try:
        placement = place_pool_entry_in_project(project, DATA, UPLOADS, entry_id, payload.arrangement_start_ticks, payload.track_id or None)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (OSError, TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    entry = placement["entry"]
    copied = placement["copied"]
    result = placement["result"]
    store.save(project)
    publish_project(project)
    for destination, _ in copied:
        publish_media_library("created", media_entry(destination))
    return {
        "project": project.model_dump(mode="json"),
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "entry": entry,
    }


@app.post("/api/projects/{project_id}/render/speech-generate")
async def render_speech_generate(project_id: str, request: RenderRequest):
    allowed_fields = {"caption", "arrangement_start_ticks", "speech_voice", "speech_speed", "speech_pitch", "speech_loudness", "speech_rows"}
    wrong_fields = sorted(request.model_fields_set - allowed_fields)
    if wrong_fields:
        raise HTTPException(422, "speech generation does not use render fields: " + ", ".join(wrong_fields))
    if request.arrangement_start_ticks is None:
        raise HTTPException(422, "speech generation requires arrangement_start_ticks")
    return await _create_and_enqueue_job(
        project_id,
        RenderMode.SPEECH_GENERATE,
        caption=request.caption,
        arrangement_start_ticks=int(request.arrangement_start_ticks),
        speech_rows=request.speech_rows,
        speech_voice=request.speech_voice,
        speech_speed=request.speech_speed,
        speech_pitch=request.speech_pitch,
        speech_loudness=request.speech_loudness,
    )


class SpeechParseRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    script: str = ""
    default_voice: str = "en_US-lessac-medium"


@app.post("/api/projects/{project_id}/speech/parse")
def speech_parse(project_id: str, payload: SpeechParseRequest) -> dict[str, Any]:
    """Parse @mention script text into default storyboard rows for table import."""
    get_project(project_id)
    from bdf_studio.core.speech import storyboard_rows_from_script
    try:
        rows = storyboard_rows_from_script(payload.script, payload.default_voice)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"rows": rows}


class SpeechPreviewLineRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    voice: str = ""
    text: str = ""
    speed: float = 1.0
    pitch: float = 0.0


@app.post("/api/projects/{project_id}/speech/preview-line")
async def speech_preview_line(project_id: str, payload: SpeechPreviewLineRequest) -> FileResponse:
    """Single-line re-render: synthesize one storyboard row independently for audition."""
    await asyncio.to_thread(get_project, project_id)
    import tempfile

    from bdf_studio.core.speech import SpeechStoryboardRow, validate_storyboard_rows
    try:
        row = validate_storyboard_rows([{"voice": payload.voice, "text": payload.text, "speed": payload.speed, "pitch": payload.pitch, "pause_after_ms": 0.0}])[0]
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    assert isinstance(row, SpeechStoryboardRow)

    def render_preview() -> Path:
        preview_dir = RENDERS / "_speech_previews"
        preview_dir.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(suffix=".wav", prefix="bdf-studio-speech-preview-", dir=str(preview_dir))
        os.close(handle)
        target = Path(name)
        try:
            render_service.speech_engine.synthesize_storyboard(target, [row])
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return target

    try:
        preview = await asyncio.to_thread(render_preview)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(500, str(exc)) from exc
    from starlette.background import BackgroundTask
    return FileResponse(preview, media_type="audio/wav", filename="speech-line-preview.wav", background=BackgroundTask(preview.unlink, missing_ok=True))


class SpeechStoryboardRequest(StrictRequestModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[dict]


@app.get("/api/projects/{project_id}/speech/storyboard")
def speech_storyboard_get(project_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    from bdf_studio.core.speech_storyboard import load_speech_storyboard_rows
    return {"rows": load_speech_storyboard_rows(DATA, project.id)}


@app.put("/api/projects/{project_id}/speech/storyboard")
def speech_storyboard_put(project_id: str, payload: SpeechStoryboardRequest) -> dict[str, Any]:
    """Persist the editable storyboard table per project; validation is loud and non-mutating."""
    project = get_project(project_id)
    from bdf_studio.core.speech_storyboard import save_speech_storyboard_rows
    try:
        rows = save_speech_storyboard_rows(DATA, project.id, payload.rows)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_speech_storyboard_update(project.id, rows)
    return {"rows": rows}


@app.post("/api/projects/{project_id}/render/text2music")
async def render_text2music(project_id: str, request: RenderRequest):
    return await _create_and_enqueue_job(
        project_id,
        RenderMode.TEXT2MUSIC,
        caption=request.caption,
        lyrics=request.lyrics,
        duration_seconds=request.duration_seconds,
        arrangement_start_ticks=request.arrangement_start_ticks,
        cover_strength=request.cover_strength,
        repaint_strength=request.repaint_strength,
        music_backend=request.music_backend,
    )


@app.post("/api/projects/{project_id}/render/repaint")
async def render_repaint(project_id: str, request: RenderRequest):
    if request.start_s is None or request.end_s is None:
        raise HTTPException(422, "repaint requires start_s and end_s")
    start_val = float(request.start_s)
    end_val = float(request.end_s)
    if not math.isfinite(start_val) or not math.isfinite(end_val):
        raise HTTPException(422, "repaint start_s and end_s must be finite")
    if start_val < 0.0:
        raise HTTPException(422, "repaint start_s must be nonnegative")
    if end_val != -1 and end_val <= start_val:
        raise HTTPException(422, "repaint end must be greater than start")
    return await _create_and_enqueue_job(project_id, RenderMode.REPAINT, request.track_id, source_audio=request.source_audio, caption=request.caption, lyrics=request.lyrics, start_s=start_val, end_s=end_val, clip_id=request.clip_id, cover_strength=request.cover_strength, repaint_strength=request.repaint_strength)


@app.post("/api/projects/{project_id}/render/separate")
async def render_separation(project_id: str, request: RenderRequest):
    return await _create_and_enqueue_job(project_id, RenderMode.SEPARATE, request.track_id, source_audio=request.source_audio, lyrics=request.lyrics, clip_id=request.clip_id, cover_strength=request.cover_strength, repaint_strength=request.repaint_strength)


@app.post("/api/projects/{project_id}/render/svc")
async def render_svc(project_id: str, request: RenderRequest):
    return await _create_and_enqueue_job(project_id, RenderMode.SVC, request.track_id, source_audio=request.source_audio, reference_voice=request.reference_voice, lyrics=request.lyrics, clip_id=request.clip_id, pitch_shift=request.pitch_shift, auto_shift=request.auto_shift, cover_strength=request.cover_strength, repaint_strength=request.repaint_strength)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    try:
        return render_service.cancel_job(job_id).model_dump(mode="json")
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/jobs/{job_id}")
def read_job(job_id: str):
    job = render_service.get_job_snapshot(job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    return job.model_dump(mode="json")


@app.get("/api/jobs")
def list_jobs():
    return [job.model_dump(mode="json") for job in sorted(render_service.snapshot_jobs(), key=lambda j: j.created_at, reverse=True)]


class VoiceRenameRequest(StrictRequestModel):
    name: str


class VoiceTrimRequest(StrictRequestModel):
    start_seconds: float
    end_seconds: float


class VoiceLikeRequest(StrictRequestModel):
    liked: bool


class MediaOrganizationRequest(StrictRequestModel):
    tags: list[str] | None = None
    folders: list[str] | None = None
    display_name: str | None = None


class SmartCollectionRequest(StrictRequestModel):
    name: str
    match: str = "all"
    rules: list[dict[str, str]]


@app.get("/api/voices")
def list_voices():
    return [voice.model_dump(mode="json") for voice in voice_library.list()]


@app.get("/api/voice-library")
def read_voice_library():
    return voice_library.library_payload()


@app.put("/api/voice-library/likes/{voice_id}")
def update_voice_like(voice_id: str, request: VoiceLikeRequest):
    try:
        voice_library.set_voice_like(voice_id, request.liked)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    payload = voice_library.library_payload()
    event_bus.publish("voice_library", {"action": "state", "voice_id": voice_id})
    return payload


@app.post("/api/voice-library/recent/{voice_id}")
def update_voice_recent(voice_id: str):
    try:
        voice_library.record_voice_use(voice_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    payload = voice_library.library_payload()
    event_bus.publish("voice_library", {"action": "state", "voice_id": voice_id})
    return payload


@app.post("/api/voices")
async def create_voice(file: Annotated[UploadFile, File(...)]):
    filename = file.filename or "reference.wav"
    suffix = Path(filename).suffix or ".wav"
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes("voice"))
    try:
        def _create_from_file() -> Any:
            with tmp_path.open("rb") as handle:
                return voice_library.create(filename, handle)

        voice = await asyncio.to_thread(_create_from_file)
    except ValueError as exc:
        sanitized = redact_log_text(_redact_string_paths(str(exc)))
        raise HTTPException(422, sanitized) from exc
    except RuntimeError as exc:
        raise HTTPException(422, "reference voice is not readable audio") from exc
    except OSError as exc:
        _reraise_if_storage_os_error(exc)
        raise HTTPException(422, "reference voice is not readable audio") from exc
    finally:
        tmp_path.unlink(missing_ok=True)
    event_bus.publish("voice_library", {"action": "created", "voice": voice.model_dump(mode="json")})
    return voice.model_dump(mode="json")


@app.get("/api/voices/{voice_id}/audio")
def voice_audio(voice_id: str):
    try:
        voice = voice_library.get(voice_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    path = Path(voice.path).resolve()
    if not voice_library.audio_path_allowed(voice, path) or not path.exists():
        raise HTTPException(404, "voice audio not found")
    return FileResponse(str(path), filename=path.name)


@app.post("/api/voices/{voice_id}/trim")
def trim_voice(voice_id: str, request: VoiceTrimRequest):
    try:
        voice = voice_library.create_trimmed_copy(voice_id, request.start_seconds, request.end_seconds)
        event_bus.publish("voice_library", {"action": "created", "voice": voice.model_dump(mode="json")})
        return voice.model_dump(mode="json")
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.patch("/api/voices/{voice_id}")
def rename_voice(voice_id: str, request: VoiceRenameRequest):
    try:
        updated = voice_library.rename(voice_id, request.name)
        event_bus.publish("voice_library", {"action": "renamed", "voice": updated.model_dump(mode="json")})
        return updated.model_dump(mode="json")
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.delete("/api/voices/{voice_id}")
def delete_voice(voice_id: str, unassign: bool = False):
    try:
        result = delete_voice_with_project_cleanup(store, voice_library, voice_id, unassign=unassign, publish_project=publish_project)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    event_bus.publish("voice_library", {"action": "deleted", "voice_id": voice_id, "unassigned": result["unassigned"]})
    return {"ok": True, **result}


def _safe_bg_catalog(fn) -> None:
    try:
        fn()
    except Exception as exc:
        sanitized = redact_log_text(_redact_string_paths(str(exc)))
        logger.warning("Background catalog operation failed: %s", sanitized)
        event_bus.publish("catalog_install_error", {"ok": False, "error": sanitized})


@app.get("/api/diffsinger/status")
def diffsinger_status():
    return render_service.diffsinger_engine.status()


@app.get("/api/diffsinger/catalog")
def diffsinger_catalog():
    return {
        "items": render_service.catalog_installer.list_diffsinger_catalog(),
    }


@app.post("/api/diffsinger/catalog/install")
async def install_diffsinger_catalog_item(request: DiffSingerCatalogInstallRequest):
    try:
        item = render_service.catalog_installer.get_item(request.item_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    if item.category not in {"diffsinger_voicebank", "diffsinger_vocoder"}:
        raise HTTPException(422, f"Item {request.item_id} is not a DiffSinger voicebank or vocoder")

    def _run() -> dict[str, Any]:
        primary = render_service.catalog_installer.install_item(request.item_id, use_mirror=request.use_mirror)
        recommended = None
        if request.include_recommended_vocoder and item.recommended_vocoder_id:
            voc_entries = {e["id"]: e for e in render_service.catalog_installer.list_diffsinger_catalog()}
            rec_entry = voc_entries.get(item.recommended_vocoder_id)
            if rec_entry and not rec_entry.get("installed"):
                recommended = render_service.catalog_installer.install_item(
                    item.recommended_vocoder_id,
                    use_mirror=request.use_mirror,
                )
        event_bus.publish("diffsinger_library", {"action": "installed_catalog", "item_id": request.item_id})
        return {**primary, "recommended_vocoder": recommended}

    if not request.wait:
        threading.Thread(target=lambda: _safe_bg_catalog(_run), daemon=True).start()
        return {"started": True, "item_id": request.item_id}
    try:
        return await asyncio.to_thread(_run)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(422, f"DiffSinger catalog install failed: {exc}") from exc


@app.get("/api/diffsinger/voicebanks")
def list_diffsinger_voicebanks():
    return [vb.to_dict() for vb in render_service.diffsinger_library.list_voicebanks()]


@app.get("/api/diffsinger/vocoders")
def list_diffsinger_vocoders():
    return [voc.to_dict() for voc in render_service.diffsinger_library.list_vocoders()]


@app.post("/api/diffsinger/import")
def import_diffsinger_path(request: DiffSingerImportPathRequest):
    if is_remote_mode() and str(env_get("BDF_STUDIO_ALLOW_REMOTE_INSTALL", "") or "").strip().lower() not in {
        "1", "true", "yes",
    }:
        raise HTTPException(
            403,
            "local path DiffSinger import is disabled in remote mode; set BDF_STUDIO_ALLOW_REMOTE_INSTALL=1 on the host to allow",
        )
    try:
        result = render_service.diffsinger_library.import_path(request.path, kind_hint=request.kind)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, zipfile.BadZipFile, EOFError, RuntimeError) as exc:
        raise HTTPException(422, str(exc) or "invalid archive") from exc
    event_bus.publish("diffsinger_library", {"action": "imported", **result})
    return result


@app.post("/api/diffsinger/import-archive")
async def import_diffsinger_archive(
    file: Annotated[UploadFile, File(...)],
    kind: Annotated[str, Form()] = "auto",
):
    if is_remote_mode() and str(env_get("BDF_STUDIO_ALLOW_REMOTE_INSTALL", "") or "").strip().lower() not in {
        "1", "true", "yes",
    }:
        raise HTTPException(
            403,
            "DiffSinger archive import is disabled in remote mode; set BDF_STUDIO_ALLOW_REMOTE_INSTALL=1 on the host to allow",
        )
    if kind not in {"auto", "voicebank", "vocoder"}:
        raise HTTPException(422, "kind must be auto, voicebank, or vocoder")
    raw_name = str(file.filename or "package.zip").replace("\\", "/").rsplit("/", 1)[-1].strip() or "package.zip"
    ext = Path(raw_name).suffix.lower()
    if ext not in {".zip", ".ouvb", ".oudep"}:
        raise HTTPException(422, "Archive upload must be a .zip, .ouvb, or .oudep file")
    raw_stem = Path(raw_name).stem
    safe_stem = sanitize_filename_component(raw_stem, fallback="package", preserve_spaces=False)
    resolved_hint = ("vocoder" if ext == ".oudep" else "auto") if kind == "auto" else kind
    tmp_path = await _stream_upload_to_tempfile(file, suffix=ext, max_bytes=_max_upload_bytes("archive"))
    try:
        result = await asyncio.to_thread(
            render_service.diffsinger_library.import_path,
            tmp_path,
            kind_hint=resolved_hint,
            name_hint=raw_stem or safe_stem,
        )
    except (ValueError, zipfile.BadZipFile, EOFError, RuntimeError) as exc:
        raise HTTPException(422, str(exc) or "invalid archive") from exc
    finally:
        tmp_path.unlink(missing_ok=True)
    event_bus.publish("diffsinger_library", {"action": "imported", **result})
    return result


@app.delete("/api/diffsinger/voicebanks/{voicebank_id:path}")
def delete_diffsinger_voicebank(voicebank_id: str):
    try:
        render_service.diffsinger_library.get_voicebank(voicebank_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    render_service.diffsinger_engine.unload()
    try:
        render_service.diffsinger_library.delete_voicebank(voicebank_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    event_bus.publish("diffsinger_library", {"action": "deleted_voicebank", "voicebank_id": voicebank_id})
    return {"ok": True, "voicebank_id": voicebank_id}


@app.delete("/api/diffsinger/vocoders/{vocoder_id:path}")
def delete_diffsinger_vocoder(vocoder_id: str):
    try:
        voc = render_service.diffsinger_library.get_vocoder(vocoder_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if voc.source != "standalone":
        raise HTTPException(422, "cannot delete a vocoder bundled inside a voicebank; delete the voicebank instead")
    render_service.diffsinger_engine.unload()
    try:
        render_service.diffsinger_library.delete_vocoder(vocoder_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    event_bus.publish("diffsinger_library", {"action": "deleted_vocoder", "vocoder_id": vocoder_id})
    return {"ok": True, "vocoder_id": vocoder_id}


@app.get("/api/uploads/{media_name}/decoded-audio")
def decoded_uploaded_audio(media_name: str):
    path = media_path_for(media_name)
    try:
        decoded = decoded_audio_cache(path, UPLOADS.parent / "decoded_audio")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return FileResponse(str(decoded), filename=f"{path.stem}.wav", media_type="audio/wav")


@app.post("/api/upload")
async def upload_file(file: Annotated[UploadFile, File(...)]):
    safe = sanitize_filename_component(file.filename or "upload.bin", fallback="upload.bin", preserve_spaces=True)
    UPLOADS.mkdir(parents=True, exist_ok=True)
    destination = UPLOADS / f"{new_id('upload')}_{safe}"
    await _stream_upload_to_path(file, destination, _max_upload_bytes("media"))
    try:
        entry = await asyncio.to_thread(media_entry, destination) if destination.suffix.lower() in AUDIO_MEDIA_EXTENSIONS else {"id": destination.name, "name": safe, "path": str(destination)}
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    publish_media_library("created", entry)
    reported_path = f"/uploads/{destination.name}" if is_remote_mode() else str(destination)
    return {"path": reported_path, "uri": f"/uploads/{destination.name}", "name": safe, "size": destination.stat().st_size}


AUDIO_MEDIA_EXTENSIONS = {".wav", ".flac", ".ogg", ".mp3", ".m4a", ".aac", ".aiff", ".aif", ".ape"}


def media_path_for(media_name: str) -> Path:
    safe = Path(media_name).name
    path = (UPLOADS / safe).resolve()
    root = UPLOADS.resolve()
    if (
        path.parent != root
        or not path.exists()
        or not path.is_file()
        or path.suffix.lower() not in AUDIO_MEDIA_EXTENSIONS
    ):
        raise HTTPException(404, "media file not found")
    return path


def media_metadata_path() -> Path:
    return UPLOADS / "media_metadata.json"


def load_media_metadata() -> dict[str, Any]:
    path = media_metadata_path()
    if not path.exists():
        return {}
    try:
        raw = json.loads(read_text_shared(path, encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def save_media_metadata(metadata: dict[str, Any]) -> None:
    atomic_write_text(media_metadata_path(), json.dumps(metadata, ensure_ascii=False, indent=2))


def media_entry(path: Path) -> dict[str, Any]:
    display_name = media_display_name(path.name)
    entry: dict[str, Any] = {
        "id": path.name,
        "name": display_name,
        "file_name": path.name,
        "path": str(path),
        "size": path.stat().st_size,
        "modified_at": path.stat().st_mtime,
        "valid": False,
    }
    try:
        info = probe_audio_file(path, decode_exact=False)
        entry.update({
            "valid": True,
            "duration_seconds": float(info["duration_seconds"]),
            "sample_rate": int(info["sample_rate"]),
            "channels": int(info["channels"]),
        })
    except Exception as exc:
        entry["error"] = str(exc)
    organization = load_media_metadata().get(path.name) or {}
    entry["tags"] = list(organization.get("tags") or [])
    entry["folders"] = list(organization.get("folders") or [])
    if organization.get("display_name"):
        entry["name"] = str(organization["display_name"])
        entry["display_name"] = entry["name"]
    return entry


def publish_media_library(action: str, media: dict[str, Any]) -> None:
    event_bus.publish("media_library", {"action": action, "media": media})


@app.get("/api/media")
def list_media_files():
    entries: list[tuple[float, Path]] = []
    for path in UPLOADS.iterdir():
        try:
            if path.is_file() and path.suffix.lower() in AUDIO_MEDIA_EXTENSIONS:
                entries.append((path.stat().st_mtime, path))
        except OSError:
            continue
    entries.sort(key=lambda item: item[0], reverse=True)
    files = []
    for _, path in entries:
        try:
            files.append(media_entry(path))
        except OSError:
            continue
    return files


@app.get("/api/media/smart-collections")
def list_media_smart_collections():
    return load_smart_collections(UPLOADS)


@app.post("/api/media/smart-collections")
def create_media_smart_collection(request: SmartCollectionRequest):
    try:
        collection = upsert_smart_collection(UPLOADS, request.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_media_library("smart_collection_updated", collection)
    return collection


@app.patch("/api/media/smart-collections/{collection_id}")
def update_media_smart_collection(collection_id: str, request: SmartCollectionRequest):
    try:
        collection = upsert_smart_collection(UPLOADS, request.model_dump(), collection_id)
    except KeyError as exc:
        raise HTTPException(404, "smart collection not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_media_library("smart_collection_updated", collection)
    return collection


@app.delete("/api/media/smart-collections/{collection_id}")
def delete_media_smart_collection(collection_id: str):
    try:
        collection = delete_smart_collection(UPLOADS, collection_id)
    except KeyError as exc:
        raise HTTPException(404, "smart collection not found") from exc
    publish_media_library("smart_collection_deleted", collection)
    return {"ok": True, "deleted": collection}


@app.patch("/api/media/{media_name}/organization")
def update_media_organization(media_name: str, request: MediaOrganizationRequest):
    media_path_for(media_name)
    try:
        entry = update_media_organization_entry(UPLOADS, media_name, request.tags, request.folders, request.display_name)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_media_library("updated", entry)
    return entry


@app.delete("/api/media/{media_name}")
def delete_media_file(media_name: str):
    path = media_path_for(media_name)
    entry = media_entry(path)
    try:
        users = projects_using_media(store, path)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if users:
        raise HTTPException(409, f"media file is used by arrangement clips in {len(users)} project(s); remove those clips before deleting it")
    delete_audio_source_and_orphaned_decode_cache(path, UPLOADS, UPLOADS.parent / "decoded_audio")
    with media_library_lock(UPLOADS):
        metadata = load_media_metadata()
        if metadata.pop(path.name, None) is not None:
            save_media_metadata(metadata)
    publish_media_library("deleted", entry)
    return {"ok": True, "deleted": entry}


@app.post("/api/projects/{project_id}/media/clip")
def place_media_clip(project_id: str, request: PlaceMediaClipRequest):
    project = get_project(project_id)
    path = media_path_for(request.media_name)
    try:
        info = probe_audio_file(path)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if request.track_id:
        try:
            track = project.track(request.track_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        if track.type not in {TrackType.AUDIO, TrackType.ACCOMPANIMENT}:
            raise HTTPException(422, "imported audio clips can only be placed on audio/accompaniment tracks; select an audio/accompaniment track or omit track_id")
    else:
        track = project.add_track(Track(name=f"Audio — {Path(media_entry(path)['name']).stem}", type=TrackType.AUDIO, color="#ff8f5a"))
    duration_ticks = project.seconds_to_ticks_from(max(0, request.start_ticks), float(info["duration_seconds"]))
    clip = AudioClip(path=str(path), start_ticks=max(0, request.start_ticks), duration_ticks=duration_ticks, label=Path(media_entry(path)["name"]).stem)
    auto_analyze_long_clip_tempo(project, clip)
    track.clips.append(clip)
    track.clips.sort(key=lambda item: item.start_ticks)
    store.save(project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "track": track.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


def _consolidation_payload(project: Project, results) -> dict:
    rows = []
    for track, consolidated, output in results:
        media = media_entry(output)
        publish_media_library("created", media)
        rows.append({
            "track": track.model_dump(mode="json"),
            "clip": consolidated.model_dump(mode="json"),
            "media": media,
        })
    first = rows[0]
    return {
        "project": project.model_dump(mode="json"),
        "results": rows,
        "track": first["track"],
        "clip": first["clip"],
        "media": first["media"],
    }


def _restore_project_tracks(project: Project, tracks: list[Track]) -> None:
    project.tracks = tracks


_DEFERRED_GENERATED_WAV_TTL_SECONDS = 120.0
_DEFERRED_GENERATED_WAV_MAX_FILES = 12
_deferred_generated_wav_cleanup: dict[str, float] = {}
_deferred_generated_wav_lock = threading.Lock()


def _generated_wav_referenced_by_saved_projects(path: Path) -> bool:
    """Fail-safe: keep a WAV while any saved project still references it (e.g. after undo)."""
    name = path.name
    try:
        candidates = list(PROJECTS.glob("*.bdfproj"))
    except OSError:
        return True
    for project_file in candidates:
        try:
            if name in project_file.read_text(encoding="utf-8", errors="ignore"):
                return True
        except OSError:
            continue
    return False


def _flush_deferred_generated_wav_cleanup(*, now: float | None = None, force: bool = False) -> None:
    """Delete deferred superseded freeze WAVs once the undo grace window/retention cap expires."""
    current = time.time() if now is None else now
    with _deferred_generated_wav_lock:
        keys = list(_deferred_generated_wav_cleanup.keys())
    overflow = max(0, len(keys) - _DEFERRED_GENERATED_WAV_MAX_FILES)
    for index, key in enumerate(keys):
        with _deferred_generated_wav_lock:
            due = _deferred_generated_wav_cleanup.get(key)
        if due is None:
            continue
        path = Path(key)
        if not path.exists():
            with _deferred_generated_wav_lock:
                _deferred_generated_wav_cleanup.pop(key, None)
            continue
        over_cap = index < overflow
        if not (force or current >= due or over_cap):
            continue
        if _generated_wav_referenced_by_saved_projects(path):
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            continue
        with _deferred_generated_wav_lock:
            _deferred_generated_wav_cleanup.pop(key, None)
        logger.info("Cleaned up superseded generated WAV after undo grace window: %s", path)


def _defer_superseded_generated_wav(path: Path) -> None:
    """Keep a superseded freeze WAV briefly so undo, preload and waveform requests never hit 404."""
    key = str(Path(path))
    with _deferred_generated_wav_lock:
        _deferred_generated_wav_cleanup[key] = time.time() + _DEFERRED_GENERATED_WAV_TTL_SECONDS
    _flush_deferred_generated_wav_cleanup()


@app.post("/api/projects/{project_id}/tracks/{track_id}/freeze")
def freeze_track_endpoint(project_id: str, track_id: str):
    project = get_project(project_id)
    try:
        project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    original_tracks = [track.model_copy(deep=True) for track in project.tracks]
    try:
        track, clip, output = freeze_track(project, track_id, UPLOADS, defer_cleanup=_defer_superseded_generated_wav)
        store.save(project)
    except ValueError as exc:
        _restore_project_tracks(project, original_tracks)
        raise HTTPException(422, str(exc)) from exc
    except Exception:
        _restore_project_tracks(project, original_tracks)
        raise
    media = media_entry(output)
    publish_media_library("created", media)
    publish_project(project)
    return {
        "project": project.model_dump(mode="json"),
        "track": track.model_dump(mode="json"),
        "clip": clip.model_dump(mode="json"),
        "media": media,
    }


@app.post("/api/projects/{project_id}/tracks/{track_id}/unfreeze")
def unfreeze_track_endpoint(project_id: str, track_id: str):
    project = get_project(project_id)
    try:
        project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    original_tracks = [track.model_copy(deep=True) for track in project.tracks]
    removed_clip_id = project.track(track_id).frozen.audio_clip_id if project.track(track_id).frozen else None
    try:
        track = unfreeze_track(project, track_id, defer_cleanup=_defer_superseded_generated_wav)
        store.save(project)
    except ValueError as exc:
        _restore_project_tracks(project, original_tracks)
        raise HTTPException(422, str(exc)) from exc
    except Exception:
        _restore_project_tracks(project, original_tracks)
        raise
    publish_project(project)
    return {
        "project": project.model_dump(mode="json"),
        "track": track.model_dump(mode="json"),
        "removed_clip_id": removed_clip_id,
    }


@app.post("/api/projects/{project_id}/tracks/{track_id}/bounce-in-place")
def bounce_in_place_endpoint(project_id: str, track_id: str, request: BounceInPlaceRequest):
    project = get_project(project_id)
    try:
        project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    original_tracks = [track.model_copy(deep=True) for track in project.tracks]
    try:
        source_track, destination_track, clip, output = bounce_track_in_place(
            project,
            track_id,
            UPLOADS,
            clip_id=request.clip_id,
            destination=request.destination,
            defer_cleanup=_defer_superseded_generated_wav,
        )
        store.save(project)
    except ValueError as exc:
        _restore_project_tracks(project, original_tracks)
        raise HTTPException(422, str(exc)) from exc
    except Exception:
        _restore_project_tracks(project, original_tracks)
        raise
    media = media_entry(output)
    publish_media_library("created", media)
    publish_project(project)
    return {
        "project": project.model_dump(mode="json"),
        "source_track": source_track.model_dump(mode="json"),
        "track": destination_track.model_dump(mode="json"),
        "clip": clip.model_dump(mode="json"),
        "media": media,
    }


def _ensure_tracks_unfrozen_before_audio_edit(tracks: list[Track]) -> None:
    for track in tracks:
        if track.frozen is not None:
            raise FrozenTrackLockError(f"track '{track.name}' is frozen; unfreeze it before editing notes, clips, or effects")


def _cleanup_generated_audio_outputs(paths: list[Path], preserve_paths: set[str] | None = None) -> None:
    preserved = preserve_paths or set()
    for path in paths:
        if str(path) not in preserved:
            path.unlink(missing_ok=True)


@app.post("/api/projects/{project_id}/clips/consolidate")
def consolidate_project_clip_selection(project_id: str, request: ConsolidateClipsRequest):
    project = get_project(project_id)
    selected_ids = set(request.clip_ids)
    affected_tracks = [track for track in project.tracks if any(clip.id in selected_ids for clip in track.clips)]
    _ensure_tracks_unfrozen_before_audio_edit(affected_tracks)
    try:
        results = consolidate_project_clips(project, request.clip_ids, UPLOADS)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        validate_project_editing_invariants(project)
        store.save(project)
    except Exception:
        _cleanup_generated_audio_outputs([output for _track, _clip, output in results])
        raise
    publish_project(project)
    return _consolidation_payload(project, results)


@app.post("/api/projects/{project_id}/tracks/{track_id}/clips/consolidate")
def consolidate_clips(project_id: str, track_id: str, request: ConsolidateClipsRequest):
    project = get_project(project_id)
    try:
        track = project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    _ensure_tracks_unfrozen_before_audio_edit([track])
    try:
        consolidated, output = consolidate_track_clips(project, track, request.clip_ids, UPLOADS)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        validate_project_editing_invariants(project)
        store.save(project)
    except Exception:
        _cleanup_generated_audio_outputs([output])
        raise
    publish_project(project)
    result_track = project.track(track_id)
    return _consolidation_payload(project, [(result_track, consolidated, output)])


@app.post("/api/projects/{project_id}/tracks/{track_id}/clips/{clip_id}/process")
def process_clip(project_id: str, track_id: str, clip_id: str, request: AudioClipProcessRequest):
    project = get_project(project_id)
    try:
        track = project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    clip = next((item for item in track.clips if item.id == clip_id), None)
    if clip is None:
        raise HTTPException(404, f"audio clip not found: {clip_id}")
    _ensure_tracks_unfrozen_before_audio_edit([track])
    original_path = clip.path
    try:
        updated, output, analyzed_bpm = process_audio_clip(
            project,
            clip,
            request.operation,
            UPLOADS,
            pitch_semitones=request.pitch_semitones,
            formant_semitones=request.formant_semitones,
            tempo_factor=request.tempo_factor,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        validate_project_editing_invariants(project)
        store.save(project)
    except Exception:
        if output is not None:
            _cleanup_generated_audio_outputs([output], preserve_paths={original_path})
        raise
    publish_project(project)
    media = None
    if output is not None:
        media = media_entry(output)
        publish_media_library("created", media)
    return {
        "project": project.model_dump(mode="json"),
        "track": track.model_dump(mode="json"),
        "clip": updated.model_dump(mode="json"),
        "media": media,
        "analyzed_bpm": analyzed_bpm,
    }


@app.post("/api/projects/{project_id}/tracks/{track_id}/clips/{clip_id}/warp")
def warp_clip(project_id: str, track_id: str, clip_id: str, request: AudioClipWarpRequest):
    project = get_project(project_id)
    try:
        track = project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    clip = next((item for item in track.clips if item.id == clip_id), None)
    if clip is None:
        raise HTTPException(404, f"audio clip not found: {clip_id}")
    _ensure_tracks_unfrozen_before_audio_edit([track])
    original_path = clip.path
    output = None
    try:
        if request.reset:
            updated, output = reset_clip_warp_markers(project, clip, UPLOADS)
        elif request.sync_project:
            updated, output = sync_clip_warp_to_project(project, clip, UPLOADS)
        elif request.mode is not None:
            updated, output = set_clip_warp_mode(project, clip, request.mode, UPLOADS)
        elif request.set_clip_start is not None:
            updated, output = set_clip_start_at_warp_position(project, clip, request.set_clip_start, UPLOADS)
        elif request.slide is not None:
            updated, output = slide_clip_warp(project, clip, request.slide, UPLOADS)
        elif request.markers is not None:
            updated, output = update_clip_warp_markers(project, clip, coerce_warp_marker_payloads(request.markers), UPLOADS)
        elif request.enabled is not None:
            updated, output = set_clip_warp_enabled(project, clip, bool(request.enabled), UPLOADS)
        else:
            raise ValueError("warp request requires enabled, markers, mode, set_clip_start, slide, reset, or sync_project")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        validate_project_editing_invariants(project)
        store.save(project)
    except Exception:
        if output is not None:
            _cleanup_generated_audio_outputs([output], preserve_paths={original_path})
        raise
    publish_project(project)
    media = None
    if output is not None:
        media = media_entry(output)
        publish_media_library("created", media)
    return {
        "project": project.model_dump(mode="json"),
        "track": track.model_dump(mode="json"),
        "clip": updated.model_dump(mode="json"),
        "media": media,
    }


@app.post("/api/projects/{project_id}/tracks/{track_id}/clips/{clip_id}/vocal-to-midi")
async def vocal_clip_to_midi(project_id: str, track_id: str, clip_id: str):
    project = await asyncio.to_thread(get_project, project_id)
    try:
        source_track = project.track(track_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    clip = next((item for item in source_track.clips if item.id == clip_id), None)
    if clip is None:
        raise HTTPException(404, f"audio clip not found: {clip_id}")
    try:
        track, provenance = await asyncio.to_thread(vocal_midi_track_from_clip, project, clip)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    validate_project_editing_invariants(project)
    await asyncio.to_thread(store.save, project)
    publish_project(project)
    return {"project": project.model_dump(mode="json"), "track": track.model_dump(mode="json"), "provenance": provenance}


@app.post("/api/projects/{project_id}/import-arrangement-files")
async def import_mixed_arrangement_files_endpoint(
    project_id: str,
    files: Annotated[list[UploadFile], File(...)],
    start_ticks: int = Form(0),
    split_polyphony: bool = Form(False),
):
    project = await asyncio.to_thread(get_project, project_id)
    if len(files) < 2:
        raise HTTPException(400, "mixed arrangement import requires at least two files")
    temporary: list[tuple[Path, str]] = []
    copied: list[tuple[Path, str]] = []
    try:
        try:
            names = [upload.filename or "input.mid" for upload in files]
            suffixes = [Path(name).suffix.lower() for name in names]
            score_suffixes = {".mid", ".midi", ".musicxml", ".xml", ".mxl", ".ufdata"}
            audio_suffixes = {".wav", ".flac", ".ogg", ".mp3", ".m4a", ".aac", ".aiff", ".aif", ".ape"}
            if any(suffix not in score_suffixes | audio_suffixes for suffix in suffixes):
                raise ValueError("mixed arrangement import supports only .mid/.midi/.musicxml/.xml/.mxl/.ufdata and .wav/.flac/.ogg/.mp3/.m4a/.aac/.aiff/.aif/.ape files")
            if not any(suffix in score_suffixes for suffix in suffixes) or not any(suffix in audio_suffixes for suffix in suffixes):
                raise ValueError("mixed arrangement import requires at least one supported score file and one supported audio file")
            staged_files: list[tuple[int, Path, str, str]] = []
            max_score_bytes = _max_upload_bytes("score")
            remaining_media_bytes = _max_upload_bytes("media")
            for index, (upload, filename, suffix) in enumerate(zip(files, names, suffixes, strict=False)):
                file_limit = min(max_score_bytes, remaining_media_bytes) if suffix in score_suffixes else remaining_media_bytes
                temp_path = await _stream_upload_to_tempfile(upload, suffix=suffix, max_bytes=file_limit)
                temporary.append((temp_path, filename))
                remaining_media_bytes -= temp_path.stat().st_size
                if remaining_media_bytes <= 0 and index + 1 < len(files):
                    raise HTTPException(413, "uploaded arrangement files exceed total size limit")
                staged_files.append((index, temp_path, filename, suffix))

            def _apply_mixed_import():
                nonlocal copied
                parsed_items: list[tuple[str, Any, str] | None] = []
                audio_sources: list[tuple[Path, str]] = []
                audio_positions: list[int] = []
                for index, temp_path, filename, suffix in staged_files:
                    if suffix in score_suffixes:
                        parsed_items.append(("score", parse_arrangement_score_file(temp_path, filename, split_polyphony), filename))
                    else:
                        safe = validate_audio_import_filename(filename)
                        audio_sources.append((temp_path, safe))
                        audio_positions.append(index)
                        parsed_items.append(None)
                copied = copy_audio_imports_to_uploads(audio_sources, UPLOADS)
                for position, audio_item in zip(audio_positions, copied, strict=False):
                    parsed_items[position] = ("audio", audio_item, audio_item[1])
                items = [item for item in parsed_items if item is not None]
                result = place_imported_mixed_file_batch(project, items, start_ticks)
                store.save(project)
                return result

            result = await asyncio.to_thread(_apply_mixed_import)
        except HTTPException:
            for destination, _ in copied:
                destination.unlink(missing_ok=True)
            raise
        except (EOFError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            for destination, _ in copied:
                destination.unlink(missing_ok=True)
            raise HTTPException(422, str(exc)) from exc
    finally:
        for temp_path, _ in temporary:
            temp_path.unlink(missing_ok=True)

    publish_project(project)
    for destination, _ in copied:
        publish_media_library("created", await asyncio.to_thread(media_entry, destination))
    return {
        "project": project.model_dump(mode="json"),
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
    }


@app.post("/api/projects/{project_id}/import-audio-files")
async def import_audio_files_endpoint(
    project_id: str,
    files: Annotated[list[UploadFile], File(...)],
    track_id: str = Form(""),
    start_ticks: int = Form(0),
):
    project = await asyncio.to_thread(get_project, project_id)
    if not files:
        raise HTTPException(400, "audio file import requires at least one audio file")
    temporary: list[tuple[Path, str]] = []
    copied: list[tuple[Path, str]] = []
    try:
        remaining_bytes = _max_upload_bytes("media")
        for index, upload in enumerate(files):
            safe = validate_audio_import_filename(upload.filename or "audio.wav")
            suffix = Path(safe).suffix.lower()
            temp_path = await _stream_upload_to_tempfile(upload, suffix=suffix, max_bytes=remaining_bytes)
            temporary.append((temp_path, safe))
            remaining_bytes -= temp_path.stat().st_size
            if remaining_bytes <= 0 and index + 1 < len(files):
                raise HTTPException(413, "uploaded audio files exceed total size limit")

        def _apply_audio_batch_import():
            nonlocal copied
            copied = copy_audio_imports_to_uploads(temporary, UPLOADS)
            result = place_imported_audio_file_batch(project, copied, track_id or None, start_ticks)
            store.save(project)
            return result

        result = await asyncio.to_thread(_apply_audio_batch_import)
    except HTTPException:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise
    except KeyError as exc:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise HTTPException(404, str(exc)) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise HTTPException(422, redact_log_text(_redact_string_paths(str(exc))) or "audio import failed") from exc
    except BaseException:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise
    finally:
        for temp_path, _ in temporary:
            temp_path.unlink(missing_ok=True)

    publish_project(project)
    for destination, _ in copied:
        publish_media_library("created", await asyncio.to_thread(media_entry, destination))
    return {
        "project": project.model_dump(mode="json"),
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "file_results": result["file_results"],
        "files_imported": result["files_imported"],
    }


@app.post("/api/projects/{project_id}/clips/import")
async def import_audio_clip(project_id: str, file: Annotated[UploadFile, File(...)], start_ticks: int = Form(0), track_id: str | None = Form(None)):
    project = await asyncio.to_thread(get_project, project_id)
    safe = sanitize_filename_component(file.filename or "clip.wav", fallback="clip.wav", preserve_spaces=True)
    if track_id:
        try:
            track = project.track(track_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        if track.type not in {TrackType.AUDIO, TrackType.ACCOMPANIMENT}:
            raise HTTPException(422, "imported audio clips can only be placed on audio/accompaniment tracks; select an audio/accompaniment track or omit track_id")
    UPLOADS.mkdir(parents=True, exist_ok=True)
    destination = UPLOADS / f"{new_id('clip')}_{safe}"
    await _stream_upload_to_path(file, destination, _max_upload_bytes("media"))
    try:
        def _apply_clip_import():
            info = probe_audio_file(destination)
            clamped_start = max(0, start_ticks)
            initial_duration_ticks = project.seconds_to_ticks_from(clamped_start, float(info["duration_seconds"]))
            analyzed_clip = AudioClip(path=str(destination), start_ticks=clamped_start, duration_ticks=initial_duration_ticks, label=Path(safe).stem)
            auto_analyze_long_clip_tempo(project, analyzed_clip)
            with store_project_mutation_lock(store, project_id):
                latest = get_project(project_id)
                if track_id:
                    try:
                        target_track = latest.track(track_id)
                    except KeyError as exc:
                        raise HTTPException(404, str(exc)) from exc
                    if target_track.type not in {TrackType.AUDIO, TrackType.ACCOMPANIMENT}:
                        raise HTTPException(422, "imported audio clips can only be placed on audio/accompaniment tracks; select an audio/accompaniment track or omit track_id")
                else:
                    target_track = latest.add_track(Track(name=f"Audio — {Path(safe).stem}", type=TrackType.AUDIO, color="#ff8f5a"))
                analyzed_clip.duration_ticks = latest.seconds_to_ticks_from(clamped_start, float(info["duration_seconds"]))
                target_track.clips.append(analyzed_clip)
                target_track.clips.sort(key=lambda item: item.start_ticks)
                store.save(latest)
                return latest, target_track, analyzed_clip

        project, track, clip = await asyncio.to_thread(_apply_clip_import)
    except HTTPException:
        destination.unlink(missing_ok=True)
        raise
    except ValueError as exc:
        destination.unlink(missing_ok=True)
        raise HTTPException(422, str(exc)) from exc
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    publish_project(project)
    publish_media_library("created", await asyncio.to_thread(media_entry, destination))
    return {"project": project.model_dump(mode="json"), "track": track.model_dump(mode="json"), "clip": clip.model_dump(mode="json")}


async def _run_sync_project_import(loader) -> dict[str, Any]:
    def _work() -> Project:
        loaded = loader()
        validate_project_editing_invariants(loaded)
        try:
            store.save(loaded)
        except OSError as exc:
            _reraise_if_storage_os_error(exc)
            raise
        return loaded

    project = await asyncio.to_thread(_work)
    publish_project(project)
    return project.model_dump(mode="json")


@app.post("/api/import/midi")
async def import_midi_file(file: Annotated[UploadFile, File(...)], general_midi: bool = Form(False)):
    suffix = Path(file.filename or "input.mid").suffix.lower() or ".mid"
    if suffix not in {".mid", ".midi"}:
        raise HTTPException(status_code=400, detail="MIDI import requires .mid or .midi")
    title = Path(file.filename or "Imported MIDI").stem
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes("score"))
    try:
        return await _run_sync_project_import(lambda: _import_midi_safe(tmp_path, title=title, general_midi=general_midi))
    finally:
        tmp_path.unlink(missing_ok=True)


@app.post("/api/import/musicxml")
async def import_musicxml_file(file: Annotated[UploadFile, File(...)], mode: str = Form("auto"), lyric_verse: str = Form("")):
    suffix = Path(file.filename or "input.musicxml").suffix.lower() or ".musicxml"
    if suffix not in {".musicxml", ".xml", ".mxl"}:
        raise HTTPException(status_code=400, detail="MusicXML import requires .musicxml, .xml, or .mxl")
    title = Path(file.filename or "Imported MusicXML").stem
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes("score"))
    try:
        return await _run_sync_project_import(
            lambda: import_musicxml(tmp_path, title=title, mode=mode, lyric_verse=lyric_verse or None)
        )
    except (EOFError, OSError, RuntimeError, TypeError, ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(422, str(exc) or "invalid MusicXML file") from exc
    finally:
        tmp_path.unlink(missing_ok=True)


@app.post("/api/import/ustx")
async def import_ustx_file(file: Annotated[UploadFile, File(...)]):
    suffix = Path(file.filename or "input.ustx").suffix.lower() or ".ustx"
    if suffix not in {".ustx", ".zip"}:
        raise HTTPException(status_code=400, detail="USTX import requires .ustx or .zip")
    tier = "media" if suffix == ".zip" else "score"
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes(tier))
    package_dir: Path | None = None

    def _run_ustx_import() -> Project:
        nonlocal package_dir
        source_path = tmp_path
        if suffix.lower() == ".zip":
            package_dir = UPLOADS / "ustx_packages" / f"pkg_{new_id('ustx')}"
            source_path = _extract_ustx_package_source(tmp_path, package_dir)
        return import_ustx(
            source_path,
            default_title=Path(file.filename or "Imported").stem,
            allowed_wave_root=package_dir,
            allow_external_waves=False,
        )

    try:
        return await _run_sync_project_import(_run_ustx_import)
    except HTTPException:
        if package_dir is not None:
            shutil.rmtree(package_dir, ignore_errors=True)
        raise
    except (EOFError, KeyError, OSError, RuntimeError, TypeError, ValueError, zipfile.BadZipFile) as exc:
        if package_dir is not None:
            shutil.rmtree(package_dir, ignore_errors=True)
        raise HTTPException(422, str(exc) or "invalid USTX file") from exc
    except Exception:
        if package_dir is not None:
            shutil.rmtree(package_dir, ignore_errors=True)
        raise
    finally:
        tmp_path.unlink(missing_ok=True)


@app.post("/api/import/ufdata")
async def import_ufdata_file(file: Annotated[UploadFile, File(...)]):
    suffix = Path(file.filename or "input.ufdata").suffix.lower() or ".ufdata"
    if suffix != ".ufdata":
        raise HTTPException(status_code=400, detail="Ufdata import requires .ufdata")
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes("score"))
    try:
        return await _run_sync_project_import(
            lambda: import_ufdata(tmp_path, default_title=Path(file.filename or "Imported").stem)
        )
    except (RuntimeError, ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        tmp_path.unlink(missing_ok=True)


@app.post("/api/import/svp")
async def import_svp_file(file: Annotated[UploadFile, File(...)]):
    suffix = Path(file.filename or "input.svp").suffix.lower() or ".svp"
    if suffix != ".svp":
        raise HTTPException(400, detail="SVP import requires .svp")
    title = Path(file.filename or "input.svp").stem
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes("score"))
    try:
        return await _run_sync_project_import(lambda: import_svp(tmp_path, title=title))
    except (RuntimeError, ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        tmp_path.unlink(missing_ok=True)

@app.post("/api/import/audio")
async def import_audio_file(file: Annotated[UploadFile, File(...)]):
    suffix = Path(file.filename or "input.wav").suffix or ".wav"
    tmp_path = await _stream_upload_to_tempfile(file, suffix=suffix, max_bytes=_max_upload_bytes("media"))
    try:
        def _import_audio_work() -> Project:
            imported = project_from_audio(tmp_path, Path(file.filename or "Imported Audio").stem)
            validate_project_editing_invariants(imported)
            store.save(imported)
            return imported

        project = await asyncio.to_thread(_import_audio_work)
        publish_project(project)
        return project.model_dump(mode="json")
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        tmp_path.unlink(missing_ok=True)


def _write_project_export(
    project_id: str,
    fmt: str,
    start_ticks: int | None = None,
    end_ticks: int | None = None,
    range_mode: str = "video",
    file_type: str = "mp4",
    video_codec: str = "h264",
    audio_codec: str = "aac",
    width: int | None = None,
    height: int | None = None,
    frame_rate: float | None = None,
    video_bitrate: str = "8M",
    audio_bitrate: str = "320k",
    use_source_codecs: bool = False,
    include_lyrics: bool = True,
    include_phonemes: bool = True,
    merge_tracks: bool = False,
    track_ids: str | None = None,
) -> Path:
    project = get_project(project_id)
    raw_title = "".join(ch if ch.isalnum() or ch in " _-" else "_" for ch in project.title).strip() or "bdf-studio"
    safe_title = sanitize_filename_component(raw_title, fallback="bdf-studio", preserve_spaces=True)
    safe_pid = sanitize_filename_component(project.id, fallback="project")
    export_dir = EXPORTS / safe_pid
    mapping = {
        "abc": (lambda p, out: export_abc_file(p, out)[0], export_dir / f"{safe_title}.abc"),
        "mid": (export_midi, export_dir / f"{safe_title}.mid"),
        "lrc": (export_lrc, export_dir / f"{safe_title}.lrc"),
        "ustx": (export_ustx, export_dir / f"{safe_title}.ustx"),
        "ufdata": (export_ufdata, export_dir / f"{safe_title}.ufdata"),
        "svp": (export_svp, export_dir / f"{safe_title}.svp"),
        "vpr": (export_vpr, export_dir / f"{safe_title}.vpr"),
    }
    supported_formats = {"wav", "stems", "mp3", "flac", "ogg", "mp4", "video", *mapping.keys()}
    if fmt not in supported_formats:
        raise HTTPException(400, f"unsupported export format: {fmt}")
    if (start_ticks is None) != (end_ticks is None):
        raise HTTPException(422, "export range requires both start_ticks and end_ticks")
    if start_ticks is not None and (start_ticks < 0 or end_ticks <= start_ticks):
        raise HTTPException(422, "export range must satisfy 0 <= start_ticks < end_ticks")
    if start_ticks is not None and fmt in {"mp4", "lrc", "ustx", "svp", "vpr", "abc"}:
        raise HTTPException(422, f"range export is currently supported for audio masters/stems plus MIDI/UFDATA score slices, not {fmt}")
    parsed_track_ids = [item.strip() for item in track_ids.split(",") if item.strip()] if track_ids is not None else None
    if track_ids is not None and track_ids != "" and not parsed_track_ids:
        raise HTTPException(422, "track_ids must specify at least one track id")
    if parsed_track_ids and start_ticks is None:
        raise HTTPException(422, "track_ids requires a MIDI/UFDATA score export range")
    if parsed_track_ids and fmt not in {"mid", "ufdata"}:
        raise HTTPException(422, "track_ids is currently supported only for MIDI/UFDATA score-range export")
    export_dir.mkdir(parents=True, exist_ok=True)
    allowed_export_roots = (
        (DATA, UPLOADS, RENDERS, PREMADE_VOICE_ROOT)
        if is_remote_mode()
        else (DATA, UPLOADS, RENDERS, PREMADE_VOICE_ROOT, store.root.parent)
    )
    try:
        with export_media_root_fence(allowed_export_roots):
            if fmt == "wav":
                path = export_dir / f"{safe_title}.wav"
                export_master_wav(project, path, start_ticks=start_ticks, end_ticks=end_ticks)
                if sf.info(str(path)).frames == 0:
                    path.unlink(missing_ok=True)
                    raise ValueError("project contains no audible or rendered audio frames to export")
            elif fmt == "stems":
                path = export_dir / f"{safe_title}_stems.zip"
                export_stems_zip(project, path, start_ticks=start_ticks, end_ticks=end_ticks)
            elif fmt in {"mp3", "flac", "ogg"}:
                path = export_dir / f"{safe_title}.{fmt}"
                export_compressed_master(project, path, fmt, start_ticks=start_ticks, end_ticks=end_ticks)
            elif fmt == "mp4":
                # CLI/MCP karaoke export always renders the current master. REST must follow
                # the same contract: reusing a same-title cached WAV here silently burns stale
                # audio into videos after the project is edited.
                with tempfile.TemporaryDirectory(prefix="bdf_studio_mp4_master_") as temporary:
                    wav = Path(temporary) / "master.wav"
                    export_master_wav(project, wav)
                    path = export_dir / f"{safe_title}.mp4"
                    export_mv_video(project, path, master_wav=wav)
            elif fmt == "video":
                settings = VideoExportSettings(
                    file_type=file_type,
                    video_codec=video_codec,
                    audio_codec=audio_codec,
                    width=width,
                    height=height,
                    frame_rate=frame_rate,
                    video_bitrate=video_bitrate,
                    audio_bitrate=audio_bitrate,
                    use_source_codecs=use_source_codecs,
                )
                suffix = settings.file_type
                path = export_dir / f"{safe_title}_video.{suffix}"
                export_project_video(project, path, range_mode=range_mode, settings=settings, start_ticks=start_ticks, end_ticks=end_ticks)
            elif fmt in mapping:
                func, path = mapping[fmt]
                export_project_value = project
                if start_ticks is not None and fmt in {"mid", "ufdata"}:
                    selected_track_ids = parsed_track_ids if parsed_track_ids else None
                    if selected_track_ids is not None:
                        known_ids = {track.id for track in project.tracks}
                        unknown = [track_id for track_id in selected_track_ids if track_id not in known_ids]
                        if unknown:
                            raise HTTPException(422, f"unknown score export track ids: {', '.join(unknown)}")
                    export_project_value = slice_project_score_range(project, start_ticks, end_ticks, track_ids=selected_track_ids)
                if fmt == "ufdata":
                    func(export_project_value, path, include_lyrics=include_lyrics, include_phonemes=include_phonemes, merge_tracks=merge_tracks)
                else:
                    func(export_project_value, path)
            else:
                raise HTTPException(400, f"unsupported export format: {fmt}")
    except HTTPException:
        raise
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return path


@app.get("/api/projects/{project_id}/export/{fmt}")
def export_project(
    project_id: str,
    fmt: str,
    start_ticks: int | None = None,
    end_ticks: int | None = None,
    range_mode: str = "video",
    file_type: str = "mp4",
    video_codec: str = "h264",
    audio_codec: str = "aac",
    width: int | None = None,
    height: int | None = None,
    frame_rate: float | None = None,
    video_bitrate: str = "8M",
    audio_bitrate: str = "320k",
    use_source_codecs: bool = False,
    include_lyrics: bool = True,
    include_phonemes: bool = True,
    merge_tracks: bool = False,
    track_ids: str | None = None,
):
    path = _write_project_export(
        project_id,
        fmt,
        start_ticks=start_ticks,
        end_ticks=end_ticks,
        range_mode=range_mode,
        file_type=file_type,
        video_codec=video_codec,
        audio_codec=audio_codec,
        width=width,
        height=height,
        frame_rate=frame_rate,
        video_bitrate=video_bitrate,
        audio_bitrate=audio_bitrate,
        use_source_codecs=use_source_codecs,
        include_lyrics=include_lyrics,
        include_phonemes=include_phonemes,
        merge_tracks=merge_tracks,
        track_ids=track_ids,
    )
    _mirror_export_to_handoff(project_id, fmt, path)
    return FileResponse(str(path), filename=path.name, media_type="text/plain; charset=utf-8" if fmt == "abc" else None)


@app.get("/api/flash/status")
def get_flash_status():
    return flash_client.status(force=True)


@app.post("/api/flash/wake")
def wake_flash_service():
    return flash_client.wake(vram=vram_manager)


@app.post("/api/flash/shutdown")
def shutdown_flash_service():
    result = flash_client.shutdown_service(timeout_s=15.0)
    return {**result, "status": flash_client.status(force=True)}


@app.post("/api/projects/{project_id}/export/abc")
def export_project_abc_endpoint(project_id: str, request: FlashAbcExportRequest):
    project = get_project(project_id)
    try:
        return project_to_abc(
            project,
            track_id=request.track_id,
            include_chords=request.include_chords,
            include_ins=request.include_ins,
        )
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/projects/{project_id}/flash/sessions")
def create_flash_project_session(project_id: str, request: FlashGenerateRequest):
    project = get_project(project_id)
    try:
        return start_flash_project_session(
            flash_client,
            project,
            caption=request.caption,
            mode=request.mode,
            track_id=request.track_id,
            include_chords=request.include_chords,
            include_ins=request.include_ins,
            lyrics=request.lyrics,
            score=request.score,
            duration=request.duration,
            seed=request.seed,
            bpm=request.bpm,
            keyscale=request.keyscale,
            timesignature=request.timesignature,
            streaming=request.streaming,
            use_abc=request.use_abc,
            vram=vram_manager,
        )
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/flash/sessions/{session_id}/events")
def get_flash_session_events(session_id: str, since: int = 0):
    return flash_client.poll_events(session_id, since=since)


@app.get("/api/flash/sessions/{session_id}/pcm")
def get_flash_session_pcm(session_id: str, start: int, end: int, mix: str = "preview"):
    pcm = flash_client.fetch_pcm(session_id, start=start, end=end, mix=mix)
    return Response(content=pcm, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@app.post("/api/flash/sessions/{session_id}/control")
def control_flash_session_endpoint(session_id: str, request: FlashSessionControlRequest):
    return flash_client.control_session(session_id, request.action)


@app.post("/api/flash/sessions/{session_id}/retake")
def retake_flash_session_endpoint(session_id: str, request: FlashRetakeRequest):
    return flash_client.retake_session(
        session_id,
        seconds=request.seconds,
        abc_prefix=request.abc_prefix,
        seed=request.seed,
    )


@app.post("/api/projects/{project_id}/flash/sessions/{session_id}/import")
async def import_flash_session_endpoint(project_id: str, session_id: str, request: FlashImportRequest):
    try:
        result = await asyncio.to_thread(
            import_flash_session_to_project,
            flash_client,
            store,
            render_service,
            project_id,
            session_id,
            UPLOADS,
            track_name=request.track_name,
            start_ticks=request.start_ticks,
            split_stems=request.split_stems,
            extract_vocal_midi=request.extract_vocal_midi,
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    publish_project(result["project"])
    media = await asyncio.to_thread(media_entry, result["audio_path"])
    publish_media_library("created", media)
    if result["separation_job"] is not None:
        render_service.enqueue_job(result["separation_job"].id)
    return {
        "project": result["project"].model_dump(mode="json"),
        "track": result["track"].model_dump(mode="json"),
        "clip": result["clip"].model_dump(mode="json"),
        "media": media,
        "separation_job": result["separation_job"].model_dump(mode="json") if result["separation_job"] else None,
    }


_MV_ANALYSIS_CACHE: dict[str, tuple[str, dict[str, Any]]] = {}
_MV_ANALYSIS_LOCK = threading.Lock()


def _mv_media_roots() -> tuple[Path, ...]:
    return (
        (DATA, UPLOADS, RENDERS, PREMADE_VOICE_ROOT)
        if is_remote_mode()
        else (DATA, UPLOADS, RENDERS, PREMADE_VOICE_ROOT, store.root.parent)
    )


def _mv_audio_fingerprint(project: Project) -> str:
    payload = project.model_dump(mode="json", exclude={"metadata", "updated_at", "render_job_awareness"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _mv_asset_path(project: Project, kind: str) -> Path | None:
    scene = project_mv_scene(project)
    raw = scene.cover if kind == "cover" else scene.background_media if kind == "background" else None
    if not raw:
        return None
    with export_media_root_fence(_mv_media_roots()):
        try:
            path = _resolve_export_media_path(raw)
        except ValueError:
            return None
    return path if path.is_file() else None


@app.get("/api/projects/{project_id}/mv/timeline")
def get_mv_timeline(project_id: str, analysis: bool = True):
    """Scene, music timeline and asset URLs for the in-app MV preview.

    Audio analysis needs a rendered master; it is cached per project and recomputed only
    when something other than project metadata changes. `analysis=false` skips the master
    render (and uses a cached analysis if one exists) so the preview can show lyrics at once.
    """
    project = get_project(project_id)
    scene = project_mv_scene(project)
    fingerprint = _mv_audio_fingerprint(project)
    with _MV_ANALYSIS_LOCK:
        cached = _MV_ANALYSIS_CACHE.get(project_id)
    audio = cached[1] if cached and cached[0] == fingerprint else None
    try:
        if audio is None and analysis:
            with tempfile.TemporaryDirectory(prefix="bdf-studio-mv-preview-") as temporary:
                wav = Path(temporary) / "master.wav"
                with export_media_root_fence(_mv_media_roots()):
                    export_master_wav(project, wav)
                audio = analyze_audio(wav) if sf.info(str(wav)).frames > 0 else None
            if audio is not None:
                with _MV_ANALYSIS_LOCK:
                    _MV_ANALYSIS_CACHE[project_id] = (fingerprint, audio)
        cover = _mv_asset_path(project, "cover")
        background = _mv_asset_path(project, "background")
        timeline = build_mv_timeline(project, cover_path=cover, title=scene.title, artist=scene.artist, analysis=audio)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    assets: dict[str, Any] = {"cover": None, "background": None, "backgroundKind": None}
    if cover is not None:
        assets["cover"] = f"/api/projects/{project_id}/mv/assets/cover?v={int(cover.stat().st_mtime)}"
    if background is not None:
        assets["background"] = f"/api/projects/{project_id}/mv/assets/background?v={int(background.stat().st_mtime)}"
        assets["backgroundKind"] = "video" if background.suffix.lower() in MV_VIDEO_SUFFIXES else "image"
    return {"scene": scene.model_dump(), "timeline": timeline, "assets": assets, "analyzed": audio is not None}


@app.get("/api/projects/{project_id}/mv/assets/{kind}")
def get_mv_asset(project_id: str, kind: str):
    if kind not in {"cover", "background"}:
        raise HTTPException(404, "unknown MV asset")
    path = _mv_asset_path(get_project(project_id), kind)
    if path is None:
        raise HTTPException(404, "MV asset not set or not readable")
    return FileResponse(str(path), headers={"Cache-Control": "no-store"})


def mount_frontend() -> None:
    custom = env_get("BDF_STUDIO_FRONTEND_DIST", "").strip()
    dist = Path(custom).expanduser() if custom else (ROOT / "frontend" / "dist")
    if dist.exists():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="frontend")


mount_frontend()


def run(argv: list[str] | None = None) -> None:
    configure_utf8_stdio()
    sanitize_windows_verbatim_runtime_paths()
    parser = argparse.ArgumentParser(prog="bdf-server")
    parser.add_argument("--host", default=env_get("BDF_STUDIO_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(env_get("BDF_STUDIO_PORT", "8787")))
    parser.add_argument("--api-token", default=env_get("BDF_STUDIO_API_TOKEN", ""))
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args(argv)
    remote = not _is_loopback_host(args.host)
    token = str(args.api_token or "").strip()
    if remote and not token:
        token = secrets.token_urlsafe(32)
    os.environ["BDF_STUDIO_HOST"] = args.host
    if token:
        os.environ["BDF_STUDIO_API_TOKEN"] = token
    set_runtime_security(api_token=token or None, remote_mode=remote)
    if token:
        display_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
        print(
            f"[BDF Studio] API authentication enabled{' (non-loopback host)' if remote else ''}: "
            f"http://{display_host}:{args.port}/ (pass configured token via Authorization, X-BDF-Studio-Token, or session cookie)"
        )
        print("[BDF Studio] API clients may also pass 'Authorization: Bearer <token>' or 'X-BDF-Studio-Token'.")
    if args.open_browser:
        browser_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
        query = f"?token={token}" if token else ""
        timer = threading.Timer(1.2, webbrowser.open, args=[f"http://{browser_host}:{args.port}/{query}"])
        timer.daemon = True
        timer.start()
    global _RUNTIME_BIND_TARGET
    _RUNTIME_BIND_TARGET = (args.host, args.port)
    try:
        uvicorn.run(app, host=args.host, port=args.port, reload=False, timeout_keep_alive=30, **uvicorn_loop_options())
    finally:
        _RUNTIME_BIND_TARGET = None
        clear_loopback_discovery()


if __name__ == "__main__":
    run()

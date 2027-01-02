from __future__ import annotations

import argparse
import asyncio
import json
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
    rename_media,
    upsert_smart_collection,
)
from bdf_studio.core.media_library import media_entry as core_media_entry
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
from bdf_studio.core.mv_scene import patch_project_mv_scene, project_mv_scene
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
from bdf_studio.core.platform_utils import configure_utf8_stdio, env_get
from bdf_studio.core.playback_loop import patch_playback_loop
from bdf_studio.core.project_locks import project_mutation_lock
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
    create_video_composer_session,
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
from bdf_studio.engines.fluidsynth import fluidsynth_status
from bdf_studio.engines.midi_ddsp import MidiDDSPEngine
from bdf_studio.engines.vram import vram_manager
from bdf_studio.exporters.abc_score import export_abc_file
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

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(env_get("BDF_STUDIO_DATA_DIR", ROOT / "data"))


def emit(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def services() -> tuple[ProjectStore, RenderService]:
    store = ProjectStore(DATA / "projects")
    service = RenderService(store, DATA / "renders")
    mirror_results: dict[str, dict] = {}

    def mirror_completed_render(job) -> None:
        handoff = handoff_service()
        try:
            artifact = handoff.mirror_completed_render(job, store.get(job.project_id))
            if artifact:
                mirror_results[job.id] = {"ok": True, "artifact": artifact}
        except Exception as exc:
            handoff.record_error("mirror_render", exc)
            mirror_results[job.id] = {"ok": False, "operation": "mirror_render", "error": str(exc)}

    service.completed_render_output_callback = mirror_completed_render
    service.handoff_mirror_results = mirror_results
    return store, service


def template_library() -> LocalTemplateLibrary:
    return LocalTemplateLibrary(DATA / "templates", DATA / "template_instances")


def sample_library() -> LocalSampleLibrary:
    return LocalSampleLibrary(DATA / "samples")


def render_job_payload(result, service: RenderService) -> dict:
    payload = result.model_dump(mode="json")
    mirror = getattr(service, "handoff_mirror_results", {}).get(result.id)
    if mirror:
        payload["handoff_mirror"] = mirror
    return payload


def handoff_service() -> HandoffService:
    # CLI processes must not spawn a second long-lived watcher; the server owns
    # background watching. Manual scan atoms still use the same bounded scanner.
    return HandoffService(DATA, background_watcher=False)


def mirror_export_to_handoff(project, output: Path, fmt: str) -> dict | None:
    if fmt not in {"wav", "stems"}:
        return None
    service = handoff_service()
    try:
        artifact = service.mirror_export_file(project, output, fmt)
    except Exception as exc:
        service.record_error("mirror_export", exc)
        return {"ok": False, "operation": "mirror_export", "error": str(exc)}
    return {"ok": True, "artifact": artifact} if artifact else None


def notify_web(project) -> None:
    try:
        import socket
        import urllib.parse
        import urllib.request

        base_url = loopback_server_base_url()
        parsed = urllib.parse.urlparse(base_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=0.25):
            pass
        body = json.dumps(project.model_dump(mode="json")).encode("utf-8")
        request = urllib.request.Request(
            base_url + "/api/internal/project-updated",
            data=body,
            headers=loopback_request_headers(),
            method="POST",
        )
        urllib.request.urlopen(request, timeout=2.0).read()
    except Exception as exc:
        import logging

        logging.getLogger(__name__).debug("notify_web skipped or failed: %s", exc)


def notify_project_deleted(project_id: str) -> None:
    try:
        import urllib.request

        body = json.dumps({"project_id": project_id}).encode("utf-8")
        request = urllib.request.Request(
            loopback_server_base_url() + "/api/internal/project-deleted",
            data=body,
            headers=loopback_request_headers(),
            method="POST",
        )
        urllib.request.urlopen(request, timeout=0.25).read()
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
        entry = next((item for item in load_pool_index(pool_root(DATA, project_id)) if item.get("source_job_id") == job_id), None)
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
        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/media-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
    except Exception:
        pass


def notify_voice_library(payload: dict) -> None:
    try:
        import urllib.request
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/voice-library-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
    except Exception:
        pass


def notify_soundfont_library(payload: dict) -> None:
    try:
        import urllib.request
        body = json.dumps(dict(payload, event="soundfont_library")).encode("utf-8")
        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/instrument-library-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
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


def notify_instrument_library(payload: dict) -> None:
    try:
        import urllib.request
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/instrument-library-updated", data=body, headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
    except Exception:
        pass


def save_and_notify(store: ProjectStore, project) -> None:
    store.save(project)
    notify_web(project)


def json_payload(raw: str):
    if raw.startswith("@"):
        candidate = Path(raw[1:])
        if not candidate.exists():
            raise FileNotFoundError(f"JSON file not found: {candidate}")
        return json.loads(candidate.read_text(encoding="utf-8"))
    candidate = Path(raw)
    try:
        if candidate.exists():
            return json.loads(candidate.read_text(encoding="utf-8"))
    except OSError:
        # Inline JSON can exceed host filename limits; it is payload text, not a path.
        pass
    return json.loads(raw)


def _handoff_directory(service: HandoffService) -> Path:
    root = service.configured_directory()
    if root is None:
        raise ValueError("configure and enable a handoff directory first")
    return root


def notify_handoff_settings() -> None:
    try:
        import urllib.request

        request = urllib.request.Request(loopback_server_base_url() + "/api/internal/handoff-settings-updated", data=b"{}", headers=loopback_request_headers(), method="POST")
        urllib.request.urlopen(request, timeout=0.25).read()
    except Exception:
        pass


def cmd_handoff(args) -> None:
    service = handoff_service()
    action = args.handoff_action
    if action == "status":
        emit(service.status())
        return
    if action == "configure":
        patch = {}
        if args.path is not None:
            patch["directory"] = args.path
        if args.enable is not None:
            patch["enabled"] = args.enable
        if args.watch_enabled is not None:
            patch["watch_enabled"] = args.watch_enabled
        if args.auto_mirror_renders is not None:
            patch["auto_mirror_renders"] = args.auto_mirror_renders
        if args.auto_mirror_exports is not None:
            patch["auto_mirror_exports"] = args.auto_mirror_exports
        settings = service.update_settings(patch)
        notify_handoff_settings()
        emit({"ok": True, "settings": settings, "status": service.status()})
        return
    if action == "scan":
        emit({"ok": True, "detected": service.scan_once(strict=True), "status": service.status()})
        return
    store, _ = services()
    project = store.get(args.project)
    root = _handoff_directory(service)
    if action == "package":
        emit(export_handoff_package(project, root))
    elif action == "stems":
        emit(prepare_stems_handoff(project, root))
    elif action == "rendered-vocal":
        emit(prepare_rendered_vocal_track(project, args.track, root))
    elif action == "clip":
        emit(prepare_clip_handoff(project, args.track, args.kind, args.clip, root))
    else:
        raise ValueError(f"unsupported handoff action: {action}")


def cmd_list_projects(args) -> None:
    store, _ = services()
    emit(store.list())


def cmd_get_project(args) -> None:
    store, _ = services()
    emit(store.get(args.project).model_dump(mode="json"))


def cmd_create_project(args) -> None:
    store, _ = services()
    project = store.create(args.title)
    notify_web(project)
    emit(project.model_dump(mode="json"))


def cmd_save_midi_sample(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    sample = sample_library().save_midi_sample(project, args.clip, args.name, args.description or "", args.tags.split(",") if args.tags else [])
    notify_sample_library("created", sample)
    emit(sample)


def cmd_save_vocal_sample(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    sample = sample_library().save_vocal_sample(project, args.track, args.clip, args.name, args.description or "", args.tags.split(",") if args.tags else [])
    notify_sample_library("created", sample)
    emit(sample)


def cmd_save_arrangement_sample(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    sample = sample_library().save_arrangement_sample(project, args.track, args.start_ticks, args.end_ticks, args.name, args.description or "", args.tags.split(",") if args.tags else [])
    notify_sample_library("created", sample)
    emit(sample)


def cmd_save_audio_sample(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    sample = sample_library().save_audio_sample(project, args.clip, args.name or "", args.description or "", args.tags.split(",") if args.tags else [], args.start_ticks, args.end_ticks)
    notify_sample_library("created", sample)
    emit(sample)


def cmd_save_video_sample(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    sample = sample_library().save_video_sample(project, args.name or "", args.description or "", args.tags.split(",") if args.tags else [])
    notify_sample_library("created", sample)
    emit(sample)


def _media_sample_insert_payload(result: dict) -> dict:
    return {key: (value.model_dump(mode="json") if hasattr(value, "model_dump") else value) for key, value in result.items()}


def cmd_insert_audio_sample(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    result = sample_library().insert_audio_sample(project, args.sample, args.start_ticks, args.target_track or None)
    save_and_notify(store, project)
    emit(_media_sample_insert_payload(result))


def cmd_insert_video_sample(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    result = sample_library().insert_video_sample(project, args.sample, args.start_ticks)
    save_and_notify(store, project)
    emit(_media_sample_insert_payload(result))


def cmd_list_samples(args) -> None:
    emit(sample_library().list_samples(args.query or ""))


def cmd_insert_sample(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    result = sample_library().insert_sample(project, args.sample, args.track, args.start_ticks)
    save_and_notify(store, project)
    emit({key: (value.model_dump(mode="json") if hasattr(value, "model_dump") else value) for key, value in result.items() if key != "project"})


def cmd_delete_sample(args) -> None:
    deleted = sample_library().delete_sample(args.sample)
    if deleted:
        notify_sample_library("deleted", sample_id=args.sample)
    emit({"ok": deleted})


def cmd_save_template(args) -> None:
    from bdf_studio.core.voice_library import PREMADE_VOICE_ROOT

    store, _ = services()
    project = store.get(args.project)
    tlib = template_library()
    allowed_roots = [DATA, PREMADE_VOICE_ROOT, store.root.parent, tlib.root.parent]
    result = tlib.save_template(
        project,
        args.name,
        args.description or "",
        args.tags.split(",") if args.tags else [],
        voice_profiles=voice_library().list(),
        allowed_media_roots=allowed_roots,
    )
    notify_template_library("created", result)
    emit(result)


def cmd_list_templates(args) -> None:
    emit(template_library().list_templates(args.query or ""))


def cmd_instantiate_template(args) -> None:
    store, _ = services()
    project = template_library().instantiate(args.template, store, args.title)
    notify_web(project)
    emit(project.model_dump(mode="json"))


def cmd_delete_template(args) -> None:
    deleted = template_library().delete_template(args.template)
    if deleted:
        notify_template_library("deleted", template_id=args.template)
    emit({"ok": deleted})


def cmd_export_template(args) -> None:
    emit(template_library().export_template(args.template, Path(args.target)))


def cmd_import_template(args) -> None:
    template = template_library().import_template(Path(args.package))
    notify_template_library("imported", template)
    emit(template)


def cmd_list_builtin_templates(args) -> None:
    emit(builtin_project_template_catalog())


def cmd_create_builtin_template(args) -> None:
    store, _ = services()
    project = build_builtin_project_template(args.template, args.title, args.locale)
    store.save(project)
    notify_web(project)
    emit(project.model_dump(mode="json"))


def cmd_duplicate_project(args) -> None:
    store, _ = services()
    source = store.get(args.project)
    duplicate = type(source).model_validate(source.model_dump())
    duplicate.id = new_id("project")
    duplicate.title = args.title or f"{source.title} Copy"
    duplicate.metadata = dict(source.metadata or {})
    duplicate.metadata["pinned"] = False
    templates = template_library()
    duplicate = templates.detach_instance_assets(duplicate)
    try:
        save_and_notify(store, duplicate)
    except Exception:
        templates.cleanup_instance_assets(duplicate.id, store=store)
        raise
    emit(duplicate.model_dump(mode="json"))


def cmd_organize_project(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    metadata = dict(project.metadata or {})
    if args.pinned is not None:
        metadata["pinned"] = args.pinned == "true"
    if args.tags is not None:
        metadata["tags"] = normalize_project_tags(args.tags.split(","))
    if args.folders is not None:
        metadata["folders"] = normalize_project_folders(args.folders.split(","))
    project.metadata = metadata
    project.save(store.path_for(project.id))
    notify_web(project)
    emit(project.model_dump(mode="json"))


def cmd_set_mv_style(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    scene = patch_project_mv_scene(project, json_payload(args.style_json))
    save_and_notify(store, project)
    emit({"project": project.id, "mv": scene.model_dump()})


def cmd_mv_still(args) -> None:
    from bdf_studio.exporters.mv_video import render_mv_stills

    store, _ = services()
    project = store.get(args.project)
    times = [float(item) for item in str(args.at).split(",") if item.strip()]
    scene = project_mv_scene(project)
    if args.style_json:
        from bdf_studio.core.mv_scene import validate_mv_scene_patch

        scene = validate_mv_scene_patch(json_payload(args.style_json), scene)
    paths = render_mv_stills(project, times, Path(args.output_dir).expanduser(), scene=scene)
    emit({"project": project.id, "stills": [str(p) for p in paths]})


def cmd_set_playback_loop(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    enabled = True if args.enabled else (False if args.disabled else None)
    loop = patch_playback_loop(project, args.start_ticks, args.end_ticks, enabled, args.clear)
    save_and_notify(store, project)
    emit({"project": project.id, "playback_loop": loop})


def cmd_delete_project(args) -> None:
    store, _ = services()
    if not store.delete(args.project):
        raise SystemExit("project not found")
    template_library().cleanup_instance_assets(args.project)
    notify_project_deleted(args.project)
    emit({"deleted": True, "project": args.project})


def cmd_chord_track(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    operation = args.operation
    if operation == "configure":
        result = configure_chord_track(project, args.visible, args.mute, args.volume).model_dump(mode="json")
    elif operation == "create":
        result = create_default_chord_clip(project, 0 if args.start_ticks is None else args.start_ticks).model_dump(mode="json")
    elif operation == "insert":
        result = insert_chord_after(project, args.clip, args.after).model_dump(mode="json")
    elif operation == "update":
        result = update_chord_event(project, args.clip, args.chord, args.root, args.quality, args.bass_pc if args.bass_pc is not None else ...).model_dump(mode="json")
    elif operation == "resize-chord":
        result = resize_chord_event(project, args.clip, args.chord, args.duration_ticks).model_dump(mode="json")
    elif operation == "resize-clip":
        result = resize_chord_clip(project, args.clip, args.duration_ticks).model_dump(mode="json")
    elif operation == "loops":
        result = set_chord_clip_loops(project, args.clip, args.loop_count).model_dump(mode="json")
    elif operation == "move":
        result = move_chord_clip(project, args.clip, 0 if args.start_ticks is None else args.start_ticks).model_dump(mode="json")
    elif operation == "duplicate":
        result = duplicate_chord_clip(project, args.clip, args.start_ticks if args.start_ticks is not None else None).model_dump(mode="json")
    elif operation == "delete-clip":
        result = {"deleted": delete_chord_clip(project, args.clip)}
    else:
        raise ValueError(f"unsupported chord operation: {operation}")
    save_and_notify(store, project)
    emit(result)


def cmd_midi_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    operation = args.operation
    if operation == "create-track":
        result = create_midi_track(project, args.name).model_dump(mode="json")
    elif operation == "create":
        result = create_midi_clip(project, args.track, args.start_ticks, args.duration_ticks or None, args.name).model_dump(mode="json")
    elif operation == "update":
        result = update_midi_clip(project, args.clip, json_payload(args.patch_json)).model_dump(mode="json")
    elif operation == "notes":
        result = replace_midi_clip_notes(project, args.clip, json_payload(args.notes_json)).model_dump(mode="json")
    elif operation == "controllers":
        result = replace_midi_clip_controller_curve(project, args.clip, args.controller, json_payload(args.points_json)).model_dump(mode="json")
    elif operation == "split":
        first, second = split_midi_clip(project, args.clip, args.split_ticks if getattr(args, "split_ticks", None) is not None else args.start_ticks)
        result = {"first": first.model_dump(mode="json"), "second": second.model_dump(mode="json")}
    elif operation == "duplicate":
        result = duplicate_midi_clip(project, args.clip).model_dump(mode="json")
    elif operation == "paste":
        clip, type_conversion = paste_midi_clip(project, args.clip, args.track, args.start_ticks)
        result = {"clip": clip.model_dump(mode="json"), "type_conversion": type_conversion}
    elif operation == "move":
        clip, type_conversion = move_midi_clip(project, args.clip, args.track, args.start_ticks)
        result = {"clip": clip.model_dump(mode="json"), "type_conversion": type_conversion}
    elif operation == "import":
        imported = import_midi(Path(args.path), title=Path(args.path).stem, general_midi=True)
        placed = place_imported_midi_project(project, imported, args.track or None, args.start_ticks)
        result = {
            "clips": [clip.model_dump(mode="json") for clip in placed["clips"]],
            "tracks": [track.model_dump(mode="json") for track in placed["tracks"]],
            "ppq_scaled": placed["ppq_scaled"],
            "tempo_map_imported": placed["tempo_map_imported"],
        }
    elif operation == "delete":
        result = {"deleted": delete_midi_clip(project, args.clip)}
    else:
        raise ValueError(f"unsupported MIDI clip operation: {operation}")
    save_and_notify(store, project)
    emit(result)


def cmd_video_track(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    uploads = DATA / "uploads"
    if args.operation == "configure":
        result = configure_video_track(project, args.visible, args.mute, args.solo, args.volume).model_dump(mode="json")
    elif args.operation == "import":
        result = import_video_clip(project, Path(args.path), uploads, args.start_ticks).model_dump(mode="json")
    elif args.operation == "replace":
        result = replace_video_clip(project, Path(args.path), uploads).model_dump(mode="json")
    elif args.operation == "update":
        patch = json_payload(args.patch_json)
        direct = {
            "scale": getattr(args, "scale", None),
            "offset_x": getattr(args, "offset_x", None),
            "offset_y": getattr(args, "offset_y", None),
            "fade_in_ms": getattr(args, "fade_in_ms", None),
            "fade_out_ms": getattr(args, "fade_out_ms", None),
        }
        patch.update({key: value for key, value in direct.items() if value is not None})
        result = update_video_clip(project, patch).model_dump(mode="json")
    elif args.operation == "detach-audio":
        result = detach_video_audio(project, uploads).model_dump(mode="json")
    elif args.operation == "reattach-audio":
        result = reattach_video_audio(project).model_dump(mode="json")
    else:
        raise ValueError(f"unsupported video operation: {args.operation}")
    save_and_notify(store, project)
    emit(result)


def _plugin_scalar(raw: str):
    try:
        value = json.loads(raw)
    except Exception:
        return raw
    if isinstance(value, (bool, int, float, str)):
        return value
    raise ValueError("plugin parameter value must be a boolean, number, or string")


def _validate_plugin_owner(project, owner: str, owner_id: str) -> str | None:
    if owner == "master":
        return None
    if not owner_id:
        raise ValueError(f"--owner-id is required for {owner} plugin inserts")
    if owner == "track":
        project.track(owner_id)
    elif owner == "bus":
        project.bus(owner_id)
    else:
        raise ValueError("plugin owner must be track, bus, or master")
    return owner_id


def cmd_plugins(args) -> None:
    from bdf_studio.core.editing import add_external_plugin_effect, locate_effect, update_effect
    from bdf_studio.engines.plugins import (
        inspect_plugin_isolated,
        plugin_capabilities,
        scan_plugin_directories,
    )

    if args.operation == "capabilities":
        emit(plugin_capabilities())
        return
    if args.operation == "scan":
        emit(scan_plugin_directories(args.scan_paths or None))
        return

    store, _ = services()
    if args.operation == "add-effect":
        if len(args.arguments) != 2:
            raise ValueError("plugins add-effect requires PROJECT and PLUGIN_PATH")
        project_id, plugin_path = args.arguments
        project = store.get(project_id)
        owner_check = _validate_plugin_owner(project, args.owner, args.owner_id)
        if args.owner == "track" and owner_check is not None:
            target_track = project.track(owner_check)
            if target_track.frozen is not None:
                from bdf_studio.core.freeze import FrozenTrackLockError

                raise FrozenTrackLockError(f"track '{target_track.name}' is frozen; unfreeze it before adding plugins")
        descriptor = inspect_plugin_isolated(plugin_path, plugin_name=args.plugin_name or None)
        with project_mutation_lock(store, project_id):
            project = store.get(project_id)
            owner_ref = _validate_plugin_owner(project, args.owner, args.owner_id)
            result = add_external_plugin_effect(project, descriptor, owner_ref).model_dump(mode="json")
            save_and_notify(store, project)
    elif args.operation == "set-parameter":
        if len(args.arguments) != 4:
            raise ValueError("plugins set-parameter requires PROJECT EFFECT_ID NAME VALUE")
        project_id, effect_id, name, raw_value = args.arguments
        with project_mutation_lock(store, project_id):
            project = store.get(project_id)
            owner_kind, owner_ref, _effect = locate_effect(project, effect_id)
            del owner_kind
            result = update_effect(project, effect_id, {"plugin_parameters": {name: _plugin_scalar(raw_value)}}, owner_ref).model_dump(mode="json")
            save_and_notify(store, project)
    else:
        raise ValueError(f"unsupported plugin operation: {args.operation}")
    emit(result)


def cmd_unison(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    if args.operation == "configure":
        result = configure_unison(project, args.track, args.enabled, args.offset_ms, args.spread).model_dump(mode="json")
    elif args.operation == "add":
        result = add_unison_voice(project, args.track, args.voice_id, args.reference_voice_path, args.gain).model_dump(mode="json")
    elif args.operation == "update":
        result = update_unison_voice(project, args.track, args.unison_voice, json_payload(args.patch_json)).model_dump(mode="json")
    elif args.operation == "duplicate":
        result = duplicate_unison_voice(project, args.track, args.unison_voice).model_dump(mode="json")
    elif args.operation == "delete":
        delete_unison_voice(project, args.track, args.unison_voice)
        result = {"deleted": True, "unison_voice": args.unison_voice}
    elif args.operation == "reorder":
        reorder_unison_voice(project, args.track, args.unison_voice, args.direction)
        result = {"reordered": True, "unison_voice": args.unison_voice}
    else:
        raise ValueError(f"unsupported unison operation: {args.operation}")
    save_and_notify(store, project)
    emit(result)


def _preset_tags(raw: str) -> list[str]:
    return [item.strip() for item in str(raw or "").split(",") if item.strip()]


def cmd_unison_preset(args) -> None:
    library = voice_library()
    if args.operation == "list":
        emit([preset.model_dump(mode="json") for preset in library.list_unison_presets()])
        return
    if args.operation == "delete":
        if not args.preset_id:
            raise SystemExit("unison-preset delete requires --preset-id")
        preset = library.delete_unison_preset(args.preset_id)
        notify_voice_library({"action": "unison_preset_deleted", "preset_id": args.preset_id})
        emit({"ok": True, "deleted": preset.model_dump(mode="json")})
        return
    if args.operation == "update":
        if not args.preset_id:
            raise SystemExit("unison-preset update requires --preset-id")
        preset = library.update_unison_preset(args.preset_id, args.name, _preset_tags(args.tags) if args.tags is not None else None, args.language)
        notify_voice_library({"action": "unison_preset_updated", "preset": preset.model_dump(mode="json")})
        emit(preset.model_dump(mode="json"))
        return

    store, _ = services()
    if not args.project_id or not args.track:
        raise SystemExit("unison-preset save/apply require --project and --track")
    project = store.get(args.project_id)
    if args.operation == "save":
        if not args.name:
            raise SystemExit("unison-preset save requires --name")
        snapshot = unison_preset_snapshot(project, args.track)
        preset = library.save_unison_preset(args.name, _preset_tags(args.tags or ""), args.language or project.track(args.track).language, snapshot["offset_ms"], snapshot["spread"], snapshot["voices"])
        notify_voice_library({"action": "unison_preset_saved", "preset": preset.model_dump(mode="json")})
        emit(preset.model_dump(mode="json"))
        return
    if args.operation == "apply":
        if not args.preset_id:
            raise SystemExit("unison-preset apply requires --preset-id")
        preset = library.get_unison_preset(args.preset_id)
        track = apply_unison_preset(project, args.track, preset, voice_library=library)
        save_and_notify(store, project)
        emit({"track": track.model_dump(mode="json"), "preset": preset.model_dump(mode="json")})
        return
    raise ValueError(f"unsupported unison preset operation: {args.operation}")


def cmd_instrument_unison_preset(args) -> None:
    library = InstrumentLibrary(DATA / "instruments")
    if args.operation == "list":
        emit([preset.model_dump(mode="json") for preset in library.list_presets()])
        return
    if args.operation == "delete":
        if not args.preset_id:
            raise SystemExit("instrument-unison-preset delete requires --preset-id")
        preset = library.delete_preset(args.preset_id)
        notify_instrument_library({"action": "instrument_unison_preset_deleted", "preset_id": args.preset_id})
        emit({"ok": True, "deleted": preset.model_dump(mode="json")})
        return
    if args.operation == "update":
        if not args.preset_id:
            raise SystemExit("instrument-unison-preset update requires --preset-id")
        preset = library.update_preset(args.preset_id, args.name, _preset_tags(args.tags) if args.tags is not None else None)
        notify_instrument_library({"action": "instrument_unison_preset_updated", "preset": preset.model_dump(mode="json")})
        emit(preset.model_dump(mode="json"))
        return

    store, _ = services()
    if not args.project_id or not args.track:
        raise SystemExit("instrument-unison-preset save/apply require --project and --track")
    project = store.get(args.project_id)
    if args.operation == "save":
        if not args.name:
            raise SystemExit("instrument-unison-preset save requires --name")
        snapshot = instrument_unison_preset_snapshot(project, args.track)
        preset = library.save_preset(args.name, _preset_tags(args.tags or ""), snapshot["offset_ms"], snapshot["spread"], snapshot["layers"])
        notify_instrument_library({"action": "instrument_unison_preset_saved", "preset": preset.model_dump(mode="json")})
        emit(preset.model_dump(mode="json"))
        return
    if args.operation == "apply":
        if not args.preset_id:
            raise SystemExit("instrument-unison-preset apply requires --preset-id")
        preset = library.get_preset(args.preset_id)
        track = apply_instrument_unison_preset(project, args.track, preset)
        save_and_notify(store, project)
        emit({"track": track.model_dump(mode="json"), "preset": preset.model_dump(mode="json")})
        return
    raise ValueError(f"unsupported instrument unison preset operation: {args.operation}")


def cmd_import_audio(args) -> None:
    store, _ = services()
    source = Path(args.path)
    if not source.exists():
        raise SystemExit(f"audio file does not exist: {source}")
    project = project_from_audio(source, args.title)
    save_and_notify(store, project)
    emit(project.model_dump(mode="json"))


def cmd_add_track(args) -> None:
    if str(args.language or "").strip().lower() not in _SUPPORTED_TRACK_LANGUAGES:
        raise ValueError(f"unsupported track language '{args.language}'; choose zh, en, ja, yue, mixed, or mixed-yue")
    store, _ = services()
    project = store.get(args.project)
    from bdf_studio.engines.diffsinger import resolve_diffsinger_quality_steps

    resolved_steps = resolve_diffsinger_quality_steps(
        quality=getattr(args, "diffsinger_quality", None),
        steps=getattr(args, "diffsinger_steps", None),
    )
    track = project.add_track(
        Track(
            name=args.name,
            type=TrackType(args.type),
            language=args.language,
            vocal_engine=getattr(args, "vocal_engine", "auto"),
            diffsinger_voicebank_id=getattr(args, "diffsinger_voicebank_id", ""),
            diffsinger_vocoder_id=getattr(args, "diffsinger_vocoder_id", ""),
            diffsinger_language=getattr(args, "diffsinger_language", ""),
            diffsinger_steps=resolved_steps,
            diffsinger_depth=getattr(args, "diffsinger_depth", 1.0),
        )
    )
    save_and_notify(store, project)
    emit(track.model_dump(mode="json"))


def cmd_update_track(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    patch = json_payload(args.patch_json) if getattr(args, "patch_json", None) else {}
    for flag, field in (
        ("vocal_engine", "vocal_engine"),
        ("diffsinger_voicebank_id", "diffsinger_voicebank_id"),
        ("diffsinger_vocoder_id", "diffsinger_vocoder_id"),
        ("diffsinger_language", "diffsinger_language"),
        ("diffsinger_quality", "diffsinger_quality"),
        ("diffsinger_steps", "diffsinger_steps"),
        ("diffsinger_depth", "diffsinger_depth"),
    ):
        val = getattr(args, flag, None)
        if val is not None:
            patch[field] = val
    track = editing.update_track(project, args.track, patch)
    save_and_notify(store, project)
    emit(track.model_dump(mode="json"))


def cmd_create_bus(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    bus = editing.create_bus(project, args.name or None, args.color or None)
    save_and_notify(store, project)
    emit(bus.model_dump(mode="json"))


def cmd_update_bus(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    bus = editing.update_bus(project, args.bus, json_payload(args.patch_json))
    save_and_notify(store, project)
    emit(bus.model_dump(mode="json"))


def cmd_delete_bus(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    editing.delete_bus(project, args.bus)
    save_and_notify(store, project)
    emit({"deleted": True, "bus": args.bus, "project": project.model_dump(mode="json")})


def _effect_target(args) -> str | None:
    return None if str(args.target).lower() == "master" else args.target


def cmd_add_effect(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    effect = editing.add_effect(project, args.type, _effect_target(args))
    save_and_notify(store, project)
    emit(effect.model_dump(mode="json"))


def cmd_update_effect(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    effect = editing.update_effect(project, args.effect, json_payload(args.patch_json), _effect_target(args))
    save_and_notify(store, project)
    emit(effect.model_dump(mode="json"))


def cmd_delete_effect(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    editing.delete_effect(project, args.effect, _effect_target(args))
    save_and_notify(store, project)
    emit({"deleted": True, "effect": args.effect})


def cmd_list_fx_library(args) -> None:
    emit(library_payload(library_root(DATA)))


def cmd_like_fx(args) -> None:
    set_effect_like(library_root(DATA), args.type, not args.unlike)
    notify_fx_library("like_updated", effect_type=args.type)
    emit(library_payload(library_root(DATA)))


def cmd_save_fx_chain(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    chain = chain_for_target(project, _effect_target(args))
    if args.effect_ids:
        wanted = {item.strip() for item in args.effect_ids.split(",") if item.strip()}
        chain = [effect for effect in chain if effect.id in wanted]
    preset = save_user_chain(library_root(DATA), args.name, [effect.model_dump(mode="json") for effect in chain])
    notify_fx_library("chain_created", chain=preset)
    emit(preset)


def cmd_apply_fx_chain(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    additions = apply_chain_to_project(project, _effect_target(args), args.chain, library_root(DATA))
    save_and_notify(store, project)
    emit({"effects": [effect.model_dump(mode="json") for effect in additions]})


def cmd_rename_fx_chain(args) -> None:
    chain = rename_user_chain(library_root(DATA), args.chain, args.name)
    notify_fx_library("chain_renamed", chain=chain)
    emit(chain)


def cmd_delete_fx_chain(args) -> None:
    delete_user_chain(library_root(DATA), args.chain)
    notify_fx_library("chain_deleted", chain_id=args.chain)
    emit({"deleted": True, "chain": args.chain})


def cmd_vocal_doubles(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    tracks = editing.create_vocal_doubles(project, args.track, args.count, args.similarity, args.randomize_user_pitch, args.seed)
    save_and_notify(store, project)
    emit({"tracks": [track.model_dump(mode="json") for track in tracks]})


def cmd_harmony_modes(args) -> None:
    emit(harmony_catalog())


def cmd_harmony(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    track = create_harmony_track(project, args.track, args.mode, args.delay_ticks, args.volume, args.scale_root, args.scale_type, args.name)
    save_and_notify(store, project)
    emit({"tracks": [track.model_dump(mode="json")]})


def cmd_pronunciation_candidates(args) -> None:
    emit({"candidates": pronunciation_candidates(args.lyric, args.language)})


def cmd_apply_pronunciation(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    note = apply_pronunciation_override(project, args.track, args.note, args.syllable)
    save_and_notify(store, project)
    emit(pronunciation_payload(note))


def cmd_apply_manual_phonemes(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    symbols = [item for item in str(args.symbols or "").split() if item]
    note = apply_manual_phoneme_override(project, args.track, args.note, symbols)
    save_and_notify(store, project)
    emit({"note": note.model_dump(mode="json")})


def cmd_reset_pronunciation(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    note = reset_pronunciation_override(project, args.track, args.note)
    save_and_notify(store, project)
    emit(pronunciation_payload(note))


def cmd_duplicate_track(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    track = editing.duplicate_track(project, args.track, args.name)
    save_and_notify(store, project)
    emit(track.model_dump(mode="json"))


def cmd_delete_track(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    editing.delete_track(project, args.track)
    save_and_notify(store, project)
    emit({"deleted": True, "track": args.track})


def cmd_reorder_track(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    track = editing.reorder_track(project, args.track, args.index)
    save_and_notify(store, project)
    emit({"track": track.model_dump(mode="json"), "order": [item.id for item in project.tracks]})


def cmd_add_note(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    note = editing.add_notes(
        project,
        args.track,
        [
            {
                "start_ticks": args.start,
                "duration_ticks": args.duration,
                "pitch": args.pitch,
                "lyric": args.lyric,
                "velocity": args.velocity,
            }
        ],
    )[0]
    save_and_notify(store, project)
    emit(note.model_dump(mode="json"))


def cmd_validate(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    result, changed = editing.validate_project_summary(project)
    if changed:
        save_and_notify(store, project)
    emit(result)


def cmd_transpose(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    track = project.track(args.track)
    mapping = transpose_notes_preserve_intervals(track.notes, args.semitones)
    lookup = dict(mapping)
    for note in track.notes:
        note.pitch = lookup[note.id]
    editing.transpose_track_pitch_automation(track, args.semitones)
    save_and_notify(store, project)
    emit({"updated": len(mapping), "intervals": "preserved"})



def cmd_ai_instrument(args) -> None:
    store, service = services()
    if args.operation == "catalog":
        availability = service.instrument_engine.availability_error() if service else MidiDDSPEngine().availability_error()
        emit({"backend": "midi-ddsp", "available": availability is None, "availability_error": availability, "truth_boundary": "Apache-2.0 MIDI-DDSP/URMP open neural approximation, not ACE proprietary instruments", "instruments": [{"name": name, **meta} for name, meta in sorted(AI_INSTRUMENTS.items())]})
        return
    project = store.get(args.project)
    if args.operation == "create":
        with project_mutation_lock(store, args.project):
            project = store.get(args.project)
            track = create_ai_instrument_track(project, args.instrument, args.name)
            save_and_notify(store, project)
        emit(track.model_dump(mode="json"))
        return
    if args.operation == "render":
        job = service.create_job(args.project, RenderMode.INSTRUMENT_RENDER, args.track)
        result = asyncio.run(service.run_instrument_render(job.id))
        notify_web(store.get(args.project))
        emit(result.model_dump(mode="json"))
        return
    raise SystemExit(f"unsupported ai-instrument operation: {args.operation}")

def cmd_instrument_unison(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    if args.operation == "configure":
        result = configure_instrument_unison(project, args.track, args.enabled, args.offset_ms, args.spread).model_dump(mode="json")
    elif args.operation == "add":
        result = add_instrument_unison_layer(project, args.track, args.instrument, args.gain).model_dump(mode="json")
    elif args.operation == "update":
        result = update_instrument_unison_layer(project, args.track, args.layer, json_payload(args.patch_json)).model_dump(mode="json")
    elif args.operation == "duplicate":
        result = duplicate_instrument_unison_layer(project, args.track, args.layer).model_dump(mode="json")
    elif args.operation == "delete":
        delete_instrument_unison_layer(project, args.track, args.layer)
        result = {"deleted": True, "layer": args.layer}
    elif args.operation == "reorder":
        reorder_instrument_unison_layer(project, args.track, args.layer, args.direction)
        result = {"reordered": True, "layer": args.layer}
    else:
        raise ValueError(f"unsupported instrument unison operation: {args.operation}")
    save_and_notify(store, project)
    emit(result)


def cmd_render_vocal(args) -> None:
    from bdf_studio.core.freeze import FrozenTrackLockError

    store, service = services()
    project = store.get(args.project)
    track = project.track(args.track)
    if track.frozen is not None:
        raise FrozenTrackLockError(f"track '{track.name}' is frozen; unfreeze it before rendering")
    job = service.create_job(args.project, RenderMode.SVS_SCORE, args.track)
    result = asyncio.run(service.run_vocal_render(job.id))
    notify_web(store.get(args.project))
    emit(render_job_payload(result, service))


def cmd_get_rendered_f0(args) -> None:
    store, service = services()
    project = store.get(args.project)
    track = project.track(args.track)
    emit(rendered_f0_payload(project, track, service.render_root / project.id / "vocal_independent_mixes"))


def cmd_vocal2bgm(args) -> None:
    store, service = services()
    job = service.create_job(args.project, RenderMode.VOCAL2BGM, args.track, source_audio=args.source_audio, caption=args.caption, clip_id=args.clip_id, music_track_classes=args.tracks.split(",") if args.tracks is not None else None)
    result = asyncio.run(service.run_music_generation(job.id, args.source_audio, args.caption))
    notify_web(store.get(args.project))
    emit(result.model_dump(mode="json"))


def cmd_instrument_layer(args) -> None:
    store, service = services()
    job = service.create_job(args.project, RenderMode.INSTRUMENT_LAYER, args.track, source_audio=args.source_audio, caption=args.caption, lyrics=args.lyrics, start_s=args.start_s, end_s=args.end_s, clip_id=args.clip_id, music_track=args.music_track)
    result = asyncio.run(service.run_music_generation(job.id, args.source_audio, args.caption))
    notify_web(store.get(args.project))
    emit(result.model_dump(mode="json"))


def cmd_add_layer_candidates(args) -> None:
    store, service = services()
    jobs = service.create_add_layer_candidate_jobs(
        args.project,
        args.layer_type,
        args.caption,
        float(args.start_s),
        float(args.end_s),
        bool(args.full_project_context),
        int(args.candidates),
        args.lyrics,
        args.custom_instrument,
    )
    results = []
    for job in jobs:
        result = asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))
        results.append(result.model_dump(mode="json"))
    notify_web(store.get(args.project))
    emit({"candidate_group_id": jobs[0].candidate_group_id if jobs else "", "jobs": results})


def cmd_commit_add_layer(args) -> None:
    _store, service = services()
    result = service.commit_add_layer_candidate(args.job)
    project = result["project"]
    notify_web(project)
    emit({
        "job": result["job"].model_dump(mode="json"),
        "track": result["track"].model_dump(mode="json"),
        "clip": result["clip"].model_dump(mode="json"),
        "already_committed": bool(result["already_committed"]),
    })


def cmd_extract_stem(args) -> None:
    store, service = services()
    job = service.create_job(args.project, RenderMode.EXTRACT_STEM, args.track, source_audio=args.source_audio, caption="", clip_id=args.clip_id, music_track=args.music_track)
    result = asyncio.run(service.run_music_generation(job.id, args.source_audio, ""))
    notify_web(store.get(args.project))
    emit(render_job_payload(result, service))


def cmd_cover(args) -> None:
    store, service = services()
    job = service.create_job(args.project, RenderMode.COVER, args.track, source_audio=args.source_audio, caption=args.caption, lyrics=args.lyrics, clip_id=args.clip_id, cover_strength=args.cover_strength)
    result = asyncio.run(service.run_music_generation(job.id, args.source_audio, args.caption))
    notify_web(store.get(args.project))
    emit(result.model_dump(mode="json"))


def cmd_text2music(args) -> None:
    store, service = services()
    job = service.create_job(args.project, RenderMode.TEXT2MUSIC, caption=args.caption, lyrics=args.lyrics, duration_seconds=args.duration, arrangement_start_ticks=args.start_ticks)
    result = asyncio.run(service.run_music_generation(job.id, None, args.caption))
    notify_web(store.get(args.project))
    emit(result.model_dump(mode="json"))


def cmd_list_sound_pool(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    entries = sorted(load_pool_index(pool_root(DATA, project.id)), key=lambda entry: float(entry.get("created_at") or 0.0), reverse=True)
    emit({"entries": entries})


def cmd_rename_sound_pool_entry(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    entry = rename_pool_entry(pool_root(DATA, project.id), args.entry, args.name)
    notify_sound_pool({"project_id": project.id, "action": "renamed", "entry": entry, "entry_id": entry["id"]})
    emit({"entry": entry})


def cmd_delete_sound_pool_entry(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    delete_pool_entry(pool_root(DATA, project.id), args.entry)
    notify_sound_pool({"project_id": project.id, "action": "deleted", "entry_id": args.entry})
    emit({"deleted": True})


def cmd_place_sound_pool_entry(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    placement = place_pool_entry_in_project(project, DATA, DATA / "uploads", args.entry, args.start_ticks, args.target_track or None)
    save_and_notify(store, project)
    for destination, _ in placement["copied"]:
        notify_media(core_media_entry(destination), "created")
    result = placement["result"]
    emit({
        "project": project.model_dump(mode="json"),
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "entry": placement["entry"],
    })


def cmd_sound_generate(args) -> None:
    store, service = services()
    job = service.create_job(
        args.project,
        RenderMode.SOUND_GENERATE,
        source_audio=args.reference_audio,
        caption=args.prompt,
        start_s=args.start,
        end_s=args.end,
        sound_pitch_shift=args.pitch,
        sound_loudness=args.loudness,
        sound_loop_ready=args.loop_ready,
        sound_loop_crossfade_ms=args.loop_crossfade_ms,
    )
    result = asyncio.run(service.run_music_generation(job.id, job.source_audio, args.prompt, args.start, args.end))
    notify_web(store.get(args.project))
    if result.status.value == "completed":
        notify_generated_sound_pool_entry(args.project, job.id)
    emit(result.model_dump(mode="json"))


def cmd_parse_speech_storyboard(args) -> None:
    store, _ = services()
    store.get(args.project)
    emit({"rows": storyboard_rows_from_script(args.script, args.voice)})


def cmd_get_speech_storyboard(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    emit({"rows": load_speech_storyboard_rows(DATA, project.id)})


def cmd_set_speech_storyboard(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    rows = json_payload(args.rows_json)
    if not isinstance(rows, list):
        raise ValueError("speech storyboard rows-json must be a JSON array")
    saved = save_speech_storyboard_rows(DATA, project.id, rows)
    notify_speech_storyboard(project.id, saved)
    emit({"rows": saved})


def cmd_speech_preview_line(args) -> None:
    store, service = services()
    store.get(args.project)
    emit(synthesize_speech_line_preview(service.speech_engine, args.output, args.voice, args.text, args.speed, args.pitch))


def cmd_speech_generate(args) -> None:
    store, service = services()
    speech_rows = None
    if args.rows_json:
        speech_rows = json_payload(args.rows_json)
        if not isinstance(speech_rows, list):
            raise ValueError("speech generation rows-json must be a JSON array")
    job = service.create_job(
        args.project,
        RenderMode.SPEECH_GENERATE,
        caption=args.script,
        arrangement_start_ticks=args.start_ticks,
        speech_rows=speech_rows,
        speech_voice=args.voice,
        speech_speed=args.speed,
        speech_pitch=args.pitch,
        speech_loudness=args.loudness,
    )
    result = asyncio.run(service.run_music_generation(job.id, None, args.script))
    notify_web(store.get(args.project))
    emit(result.model_dump(mode="json"))


def cmd_get_video_composer(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    emit({"sessions": video_composer_sessions(project)})


def cmd_create_video_composer_session(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    if project.video_track.clip is None:
        raise ValueError("Video Composer requires an imported video")
    session = create_video_composer_session(project, args.title or "")
    save_and_notify(store, project)
    emit(session)


def cmd_video_compose(args) -> None:
    store, service = services()
    project = store.get(args.project)
    session_id = args.session_id or ""
    sessions = video_composer_sessions(project)
    existing_session = next((item for item in sessions if item.get("id") == session_id), None) if session_id else None
    if session_id and existing_session is None:
        raise KeyError("video composer session not found")
    prior_prompts = [message.get("text", "") for message in (existing_session or {}).get("messages", []) if message.get("role") == "user"]
    prepared = prepare_video_music_scoring(project, args.prompt, args.use_loop, prior_prompts, args.backend, flash_client=service.flash_client)
    job = service.create_job(
        project.id,
        RenderMode.TEXT2MUSIC,
        caption=prepared["caption"],
        duration_seconds=prepared["duration_seconds"],
        arrangement_start_ticks=prepared["start_ticks"],
        music_backend=args.backend,
    )
    try:
        with project_mutation_lock(store, args.project):
            latest = store.get(args.project)
            if session_id and not any(
                item.get("id") == session_id for item in latest.metadata.get("video_composer_sessions", [])
            ):
                raise KeyError("video composer session not found")
            use_session_id = session_id or create_video_composer_session(latest, args.session_title)["id"]
            session = record_video_composer_generation(latest, use_session_id, args.prompt, prepared, job.id)
            store.save(latest)
    except Exception:
        service.cancel_job(job.id)
        raise
    result = asyncio.run(service.run_music_generation(job.id, None, prepared["caption"]))
    notify_web(store.get(args.project))
    emit({"session": session, "job": result.model_dump(mode="json"), "analysis": prepared["analysis"], "caption": prepared["caption"]})


def cmd_analyze_music_enhancement(args) -> None:
    _store, service = services()
    emit(service.analyze_music_enhancement_selection(args.project, args.start, args.end))


def cmd_music_enhance(args) -> None:
    store, service = services()
    job = service.create_music_enhancement_job(args.project, args.start, args.end, args.caption, args.lyrics, args.consistency, args.key, music_backend=args.music_backend)
    result = asyncio.run(service.run_music_generation(job.id, job.source_audio, args.caption, args.start, args.end))
    notify_web(store.get(args.project))
    emit(result.model_dump(mode="json"))


def cmd_commit_enhancement(args) -> None:
    _store, service = services()
    result = service.commit_enhancement(args.job, args.placement)
    project = result["project"]
    notify_web(project)
    payload = {
        "job": result["job"].model_dump(mode="json"),
        "track": result["track"].model_dump(mode="json"),
        "clip": result["clip"].model_dump(mode="json"),
        "already_committed": bool(result["already_committed"]),
    }
    if result.get("replacement") is not None:
        payload["replacement"] = result["replacement"]
    emit(payload)


def cmd_repaint(args) -> None:
    store, service = services()
    job = service.create_job(args.project, RenderMode.REPAINT, args.track, source_audio=args.source_audio, caption=args.caption, lyrics=args.lyrics, start_s=args.start, end_s=args.end, clip_id=args.clip_id, repaint_strength=args.repaint_strength)
    result = asyncio.run(service.run_music_generation(job.id, args.source_audio, args.caption, args.start, args.end))
    notify_web(store.get(args.project))
    emit(result.model_dump(mode="json"))


def cmd_separate(args) -> None:
    store, service = services()
    job = service.create_job(args.project, RenderMode.SEPARATE, args.track, source_audio=args.source_audio, clip_id=args.clip_id)
    result = asyncio.run(service.run_separation(job.id, args.source_audio))
    notify_web(store.get(args.project))
    emit(render_job_payload(result, service))


def cmd_svc(args) -> None:
    store, service = services()
    job = service.create_job(args.project, RenderMode.SVC, args.track, source_audio=args.source_audio, reference_voice=args.reference_voice, clip_id=args.clip_id, pitch_shift=args.pitch_shift, auto_shift=args.auto_shift)
    result = asyncio.run(service.run_svc(job.id, args.source_audio, args.reference_voice))
    notify_web(store.get(args.project))
    emit(render_job_payload(result, service))


def server_cancel_job(job_id: str) -> dict | None:
    import urllib.error
    import urllib.parse
    import urllib.request

    try:
        encoded_job_id = urllib.parse.quote(str(job_id), safe="")
        request = urllib.request.Request(f"{loopback_server_base_url()}/api/jobs/{encoded_job_id}/cancel", data=b"{}", headers=loopback_request_headers(), method="POST")
        with urllib.request.urlopen(request, timeout=1.0) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail", exc.reason)
        except Exception:
            detail = exc.reason
        raise SystemExit(f"server cancel failed ({exc.code}): {detail}") from exc
    except TimeoutError as exc:
        raise SystemExit(
            "timed out contacting live BDF Studio server to cancel render job; retry when server responds"
        ) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise SystemExit(
                "timed out contacting live BDF Studio server to cancel render job; retry when server responds"
            ) from exc
        return None
    except Exception:
        return None


def cmd_list_render_jobs(args) -> None:
    _, service = services()
    jobs = sorted(service.load_jobs_snapshot().values(), key=lambda job: job.created_at, reverse=True)
    emit([job.model_dump(mode="json") for job in jobs])


def cmd_get_render_job(args) -> None:
    _, service = services()
    job = service.load_jobs_snapshot().get(args.job)
    if job is None:
        raise SystemExit(f"render job not found: {args.job}")
    emit(job.model_dump(mode="json"))


def cmd_cancel_render_job(args) -> None:
    server_result = server_cancel_job(args.job)
    if server_result is not None:
        emit(server_result)
        return
    _, service = services()
    try:
        cancelled = service.cancel_offline_job(args.job)
    except KeyError as exc:
        raise SystemExit(exc.args[0] if exc.args else f"render job not found: {args.job}") from exc
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    emit(cancelled.model_dump(mode="json"))


def _export_track_ids(args) -> list[str] | None:
    raw_track_ids = getattr(args, "track_ids", None)
    if raw_track_ids is None:
        return None
    values = [item.strip() for item in str(raw_track_ids).split(",") if item.strip()]
    if not values:
        raise SystemExit("--track-ids must contain at least one non-empty track id")
    return values


def cmd_export(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    output = Path(args.output)
    if (args.start_ticks is None) != (args.end_ticks is None):
        raise SystemExit("export range requires both --start-ticks and --end-ticks")
    if getattr(args, "track_ids", None) and args.start_ticks is None:
        raise SystemExit("--track-ids requires --start-ticks and --end-ticks")
    requested_track_ids = _export_track_ids(args)
    if requested_track_ids is not None:
        known_ids = {track.id for track in project.tracks}
        unknown = [track_id for track_id in requested_track_ids if track_id not in known_ids]
        if unknown:
            raise SystemExit(f"unknown score export track ids: {', '.join(unknown)}")
    if args.start_ticks is not None:
        if args.start_ticks < 0 or args.end_ticks <= args.start_ticks:
            raise SystemExit("export range must satisfy 0 <= --start-ticks < --end-ticks")
        if getattr(args, "track_ids", None) and args.format not in {"mid", "ufdata"}:
            raise SystemExit("--track-ids is currently supported only for MIDI/UFDATA score-range export")
        if args.format not in {"wav", "mp3", "flac", "ogg", "stems", "video", "mid", "ufdata"}:
            raise SystemExit(f"range export is currently supported for audio masters/stems, Export Video, and MIDI/UFDATA score slices, not {args.format}")
    if args.format == "mid":
        export_midi(slice_project_score_range(project, args.start_ticks, args.end_ticks, track_ids=requested_track_ids) if args.start_ticks is not None else project, output)
    elif args.format == "abc":
        export_abc_file(project, output)
    elif args.format == "lrc":
        export_lrc(project, output)
    elif args.format == "ustx":
        export_ustx(project, output)
    elif args.format == "ufdata":
        export_ufdata(slice_project_score_range(project, args.start_ticks, args.end_ticks, track_ids=requested_track_ids) if args.start_ticks is not None else project, output, include_lyrics=not args.ufdata_exclude_lyrics, include_phonemes=not args.ufdata_exclude_phonemes, merge_tracks=args.ufdata_merge_tracks)
    elif args.format == "svp":
        export_svp(project, output)
    elif args.format == "vpr":
        export_vpr(project, output)
    elif args.format == "wav":
        import soundfile as _sf
        export_master_wav(project, output, start_ticks=args.start_ticks, end_ticks=args.end_ticks)
        if _sf.info(str(output)).frames == 0:
            output.unlink(missing_ok=True)
            raise ValueError("project contains no audible or rendered audio frames to export")
    elif args.format == "stems":
        export_stems_zip(project, output, start_ticks=args.start_ticks, end_ticks=args.end_ticks)
    elif args.format in {"mp3", "flac", "ogg"}:
        export_compressed_master(project, output, args.format, start_ticks=args.start_ticks, end_ticks=args.end_ticks)
    elif args.format == "mp4":
        from bdf_studio.exporters.mv_video import export_mv_video

        export_mv_video(project, output)
    elif args.format == "video":
        settings = VideoExportSettings(
            file_type=args.video_file_type,
            video_codec=args.video_codec,
            audio_codec=args.video_audio_codec,
            width=args.video_width,
            height=args.video_height,
            frame_rate=args.video_frame_rate,
            video_bitrate=args.video_bitrate,
            audio_bitrate=args.video_audio_bitrate,
            use_source_codecs=args.use_source_codecs,
        )
        export_project_video(project, output, range_mode=args.video_range_mode, settings=settings, start_ticks=args.start_ticks, end_ticks=args.end_ticks)
    else:
        raise SystemExit(f"unsupported format {args.format}")
    mirror = mirror_export_to_handoff(project, output, args.format)
    payload = {"output": str(output), "format": args.format, "bytes": output.stat().st_size}
    if mirror is not None:
        payload["handoff_mirror"] = mirror
    emit(payload)


def cmd_batch_add_notes(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    added = editing.add_notes(project, args.track, json_payload(args.notes_json))
    save_and_notify(store, project)
    emit([note.model_dump(mode="json") for note in added])


def cmd_update_note(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    note = editing.update_note(project, args.track, args.note, json_payload(args.patch_json))
    save_and_notify(store, project)
    emit(note.model_dump(mode="json"))


def cmd_split_note(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    first, second = editing.split_note(project, args.track, args.note, args.split_ticks)
    save_and_notify(store, project)
    emit({"first": first.model_dump(mode="json"), "second": second.model_dump(mode="json")})


def cmd_insert_melisma(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    melisma, notes = editing.insert_melismatic_note(project, args.track, args.note, args.start_ticks, args.duration_ticks, args.pitch)
    save_and_notify(store, project)
    emit({"melisma": melisma.model_dump(mode="json"), "notes": [note.model_dump(mode="json") for note in notes]})


def cmd_merge_notes(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    merged = editing.merge_notes(project, args.track, json_payload(args.note_ids_json))
    save_and_notify(store, project)
    emit(merged.model_dump(mode="json"))


def cmd_ripple_delete_range(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    result = editing.ripple_delete_time_range(project, args.start_ticks, args.end_ticks)
    save_and_notify(store, project)
    emit(result)


def cmd_delete_note(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    if not editing.delete_note(project, args.track, args.note):
        raise SystemExit("note not found")
    save_and_notify(store, project)
    emit({"deleted": True, "note": args.note})


def cmd_set_expression(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    points = editing.set_automation_lane(project, args.track, args.lane, json_payload(args.points_json))
    save_and_notify(store, project)
    emit([point.model_dump(mode="json") for point in points])


def cmd_upsert_breath(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    breath = editing.upsert_breath(project, args.track, json_payload(args.breath_json), args.breath_id)
    save_and_notify(store, project)
    emit(breath.model_dump(mode="json"))


def cmd_delete_breath(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    if not editing.delete_breath(project, args.track, args.breath):
        raise SystemExit("breath not found")
    save_and_notify(store, project)
    emit({"deleted": True, "breath": args.breath})


def cmd_list_media(args) -> None:
    emit(list_media(DATA / "uploads"))


def cmd_list_smart_collections(args) -> None:
    emit(load_smart_collections(DATA / "uploads"))


def cmd_save_smart_collection(args) -> None:
    payload = {"name": args.name, "match": args.match, "rules": json_payload(args.rules_json)}
    try:
        collection = upsert_smart_collection(DATA / "uploads", payload, args.collection_id)
    except (KeyError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    notify_media(collection, "smart_collection_updated")
    emit(collection)


def cmd_delete_smart_collection(args) -> None:
    try:
        collection = delete_smart_collection(DATA / "uploads", args.collection_id)
    except KeyError as exc:
        raise SystemExit(str(exc)) from exc
    notify_media(collection, "smart_collection_deleted")
    emit({"ok": True, "deleted": collection})


def cmd_filter_media_smart_collection(args) -> None:
    collection = next((item for item in load_smart_collections(DATA / "uploads") if item.get("id") == args.collection_id), None)
    if collection is None:
        raise SystemExit("smart collection not found")
    emit(filter_media_smart_collection(list_media(DATA / "uploads"), collection))


def cmd_import_audio_files(args) -> None:
    store, _ = services()
    sources = []
    for raw in args.paths:
        path = Path(raw)
        if not path.exists():
            raise SystemExit(f"audio file does not exist: {path}")
        sources.append((path, path.name))
    copied = []
    try:
        with project_mutation_lock(store, args.project):
            project = store.get(args.project)
            copied = copy_audio_imports_to_uploads(sources, DATA / "uploads")
            result = place_imported_audio_file_batch(project, copied, args.track_id or None, args.start_ticks)
            store.save(project)
    except Exception:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise
    notify_web(project)
    for destination, _ in copied:
        notify_media(core_media_entry(destination), "created")
    emit({
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "clips": [clip.model_dump(mode="json") for clip in result["clips"]],
        "file_results": result["file_results"],
        "files_imported": result["files_imported"],
    })


def cmd_import_arrangement_files(args) -> None:
    store, _ = services()
    score_suffixes = {".mid", ".midi", ".musicxml", ".xml", ".mxl", ".ufdata"}
    audio_suffixes = {".wav", ".flac", ".ogg", ".mp3", ".m4a", ".aac", ".aiff", ".aif", ".ape"}
    paths = [Path(raw) for raw in args.paths]
    for path in paths:
        if not path.exists():
            raise SystemExit(f"arrangement import file does not exist: {path}")
    suffixes = [path.suffix.lower() for path in paths]
    if len(paths) < 2 or any(suffix not in score_suffixes | audio_suffixes for suffix in suffixes) or not any(suffix in score_suffixes for suffix in suffixes) or not any(suffix in audio_suffixes for suffix in suffixes):
        raise SystemExit("mixed arrangement import requires at least one supported score file and one supported audio file")
    items = []
    audio_sources = []
    audio_positions = []
    for index, (path, suffix) in enumerate(zip(paths, suffixes, strict=False)):
        if suffix in score_suffixes:
            items.append(("score", parse_arrangement_score_path(path, args.split_polyphony), path.name))
        else:
            audio_sources.append((path, path.name))
            audio_positions.append(index)
            items.append(None)
    copied = []
    try:
        with project_mutation_lock(store, args.project):
            project = store.get(args.project)
            copied = copy_audio_imports_to_uploads(audio_sources, DATA / "uploads")
            for position, audio_item in zip(audio_positions, copied, strict=False):
                items[position] = ("audio", audio_item, audio_item[1])
            result = place_imported_mixed_file_batch(project, [item for item in items if item is not None], args.start_ticks)
            store.save(project)
    except Exception:
        for destination, _ in copied:
            destination.unlink(missing_ok=True)
        raise
    notify_web(project)
    for destination, _ in copied:
        notify_media(core_media_entry(destination), "created")
    emit({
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


def cmd_place_media_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    track, clip = place_media_clip(store, project, DATA / "uploads", args.media_name, args.start_ticks, args.track_id)
    notify_web(project)
    emit({"track": track.model_dump(mode="json"), "clip": clip.model_dump(mode="json")})


def _comma_labels(value: str | None) -> list[str] | None:
    if value is None:
        return None
    return [item.strip() for item in value.split(",")]


def cmd_organize_media(args) -> None:
    entry = update_media_organization_entry(
        DATA / "uploads",
        args.media_name,
        _comma_labels(args.tags),
        _comma_labels(args.folders),
        args.display_name,
    )
    notify_media(entry, "updated")
    emit(entry)


def cmd_rename_media(args) -> None:
    entry = rename_media(DATA / "uploads", args.media_name, args.display_name or "")
    notify_media(entry, "updated")
    emit(entry)


def cmd_delete_media(args) -> None:
    store, _ = services()
    entry = delete_media_file(store, DATA / "uploads", args.media_name)
    notify_media(entry, "deleted")
    emit({"ok": True, "deleted": entry})


def cmd_set_clip_color(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    kind, clip = editing.set_clip_color(project, args.clip, args.color or None)
    save_and_notify(store, project)
    emit({"kind": kind, "clip": clip.model_dump(mode="json")})


def cmd_upsert_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    clip = editing.upsert_audio_clip(project, args.track, json_payload(args.clip_json), args.clip_id)
    save_and_notify(store, project)
    emit(clip.model_dump(mode="json"))


def _ensure_tracks_unfrozen(tracks: list[Any]) -> None:
    for track in tracks:
        if track.frozen is not None:
            raise FrozenTrackLockError(f"track '{track.name}' is frozen; unfreeze it before editing notes, clips, or effects")


def _cleanup_generated_audio_outputs(paths: list[Path | None], preserve_paths: set[str] | None = None) -> None:
    preserved = preserve_paths or set()
    for path in paths:
        if path is not None and str(path) not in preserved:
            Path(str(path)).unlink(missing_ok=True)


def cmd_consolidate_clips(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    project.track(args.track)
    clip_ids = [item for item in str(args.clip_ids).split(",") if item]
    selected_ids = set(clip_ids)
    affected_tracks = [track for track in project.tracks if any(clip.id in selected_ids for clip in track.clips)]
    _ensure_tracks_unfrozen(affected_tracks)
    try:
        results = consolidate_project_clips(project, clip_ids, DATA / "uploads")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    try:
        save_and_notify(store, project)
    except Exception:
        _cleanup_generated_audio_outputs([output for _result_track, _consolidated, output in results])
        raise
    rows = []
    for result_track, consolidated, output in results:
        media = core_media_entry(output)
        notify_media(media, "created")
        rows.append({"track": result_track.model_dump(mode="json"), "clip": consolidated.model_dump(mode="json"), "media": media})
    emit({"results": rows, "track": rows[0]["track"], "clip": rows[0]["clip"], "media": rows[0]["media"]})


def cmd_bounce_in_place(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    project.track(args.track)
    try:
        source_track, destination_track, clip, output = bounce_track_in_place(
            project,
            args.track,
            DATA / "uploads",
            clip_id=args.clip,
            destination=args.destination,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    media = core_media_entry(output)
    notify_media(media, "created")
    emit({
        "source_track": source_track.model_dump(mode="json"),
        "track": destination_track.model_dump(mode="json"),
        "clip": clip.model_dump(mode="json"),
        "media": media,
    })


def cmd_freeze_track(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    project.track(args.track)
    try:
        track, clip, output = freeze_track(project, args.track, DATA / "uploads")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    media = core_media_entry(output)
    notify_media(media, "created")
    emit({"track": track.model_dump(mode="json"), "clip": clip.model_dump(mode="json"), "media": media})


def cmd_unfreeze_track(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    project.track(args.track)
    try:
        track = unfreeze_track(project, args.track)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit({"track": track.model_dump(mode="json")})


def cmd_process_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    track = project.track(args.track)
    clip = next((item for item in track.clips if item.id == args.clip), None)
    if clip is None:
        raise SystemExit("clip not found")
    _ensure_tracks_unfrozen([track])
    original_path = str(clip.path)
    try:
        updated, output, analyzed_bpm = process_audio_clip(
            project,
            clip,
            args.operation,
            DATA / "uploads",
            pitch_semitones=args.pitch_semitones,
            formant_semitones=args.formant_semitones,
            tempo_factor=args.tempo_factor,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    try:
        save_and_notify(store, project)
    except Exception:
        _cleanup_generated_audio_outputs([output], preserve_paths={original_path})
        raise
    media = None
    if output is not None:
        media = core_media_entry(output)
        notify_media(media, "created")
    emit({"clip": updated.model_dump(mode="json"), "media": media, "analyzed_bpm": analyzed_bpm})


def cmd_warp_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    track = project.track(args.track)
    clip = next((item for item in track.clips if item.id == args.clip), None)
    if clip is None:
        raise SystemExit("clip not found")
    _ensure_tracks_unfrozen([track])
    original_path = str(clip.path)
    try:
        output = None
        if args.reset:
            updated, output = reset_clip_warp_markers(project, clip, DATA / "uploads")
        elif args.sync_project:
            updated, output = sync_clip_warp_to_project(project, clip, DATA / "uploads")
        elif args.mode:
            updated, output = set_clip_warp_mode(project, clip, args.mode, DATA / "uploads")
        elif args.set_clip_start is not None:
            updated, output = set_clip_start_at_warp_position(project, clip, args.set_clip_start, DATA / "uploads")
        elif args.slide is not None:
            updated, output = slide_clip_warp(project, clip, args.slide, DATA / "uploads")
        elif args.markers_json:
            markers = coerce_warp_marker_payloads(json_payload(args.markers_json))
            updated, output = update_clip_warp_markers(project, clip, markers, DATA / "uploads")
        elif args.enabled is not None or args.disabled:
            updated, output = set_clip_warp_enabled(project, clip, bool(args.enabled) and not args.disabled, DATA / "uploads")
        else:
            raise SystemExit("provide --enabled/--disabled, --markers-json, --sync-project, --mode, --set-clip-start, --slide, or --reset")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    try:
        save_and_notify(store, project)
    except Exception:
        _cleanup_generated_audio_outputs([output], preserve_paths={original_path})
        raise
    media = None
    if output is not None:
        media = core_media_entry(output)
        notify_media(media, "created")
    emit({"clip": updated.model_dump(mode="json"), "media": media})


def cmd_set_clip_bpm(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    source_track = project.track(args.track)
    clip = next((item for item in source_track.clips if item.id == args.clip), None)
    if clip is None:
        raise SystemExit("clip not found")
    if args.clear and args.bpm is not None:
        raise SystemExit("choose either --bpm or --clear")
    if not args.clear and args.bpm is None:
        raise SystemExit("provide --bpm or --clear")
    try:
        set_clip_analyzed_bpm(clip, None if args.clear else args.bpm)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit({"clip": clip.model_dump(mode="json")})


def cmd_clip_vocal_to_midi(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    source_track = project.track(args.track)
    clip = next((item for item in source_track.clips if item.id == args.clip), None)
    if clip is None:
        raise SystemExit("clip not found")
    try:
        track, provenance = vocal_midi_track_from_clip(project, clip)
        editing.validate_project(project)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit({"track": track.model_dump(mode="json"), "provenance": provenance})


def cmd_delete_clip_time_range(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = delete_clip_time_range_operation(project, args.start_ticks, args.end_ticks)
    except (TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_set_clip_time_range_disabled(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = set_clip_time_range_disabled_operation(project, args.start_ticks, args.end_ticks, not args.enable)
    except (TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_move_clip_time_range(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = move_clip_time_range_operation(project, args.start_ticks, args.end_ticks, args.delta_ticks)
    except (TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_move_arrangement_range(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        media_ids = [item.strip() for item in str(args.media_track_ids or "").split(",") if item.strip()]
        vocal_ids = [item.strip() for item in str(args.vocal_track_ids or "").split(",") if item.strip()]
        result = move_arrangement_time_range(project, media_ids, vocal_ids, args.start_ticks, args.end_ticks, args.delta_ticks, getattr(args, "track_delta", 0))
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)



def cmd_duplicate_arrangement_range(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        media_ids = [item.strip() for item in str(args.media_track_ids or "").split(",") if item.strip()]
        vocal_ids = [item.strip() for item in str(args.vocal_track_ids or "").split(",") if item.strip()]
        result = duplicate_arrangement_time_range(project, media_ids, vocal_ids, args.start_ticks, args.end_ticks)
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_paste_arrangement_range(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        payload = json_payload(args.clipboard_json)
        if not isinstance(payload, dict):
            raise ValueError("arrangement paste clipboard JSON must be an object")
        result = paste_arrangement_time_range(
            project,
            payload.get("audio_items") or [],
            payload.get("midi_items") or [],
            payload.get("vocal_items") or [],
            args.cursor_ticks,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_split_clip_time_range(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = split_clip_time_range_operation(project, args.start_ticks, args.end_ticks)
    except (TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_vocal_range(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        if args.operation == "copy":
            notes = copy_vocal_note_range(project, args.track, args.start_ticks, args.end_ticks, zero_based=True)
            emit({"notes": [note.model_dump(mode="json") for note in notes], "count": len(notes)})
            return
        if args.operation == "split":
            result = split_vocal_note_range(project, args.track, args.start_ticks, args.end_ticks)
        elif args.operation == "delete":
            result = delete_vocal_note_range(project, args.track, args.start_ticks, args.end_ticks)
        elif args.operation == "move":
            result = move_vocal_note_range(project, args.track, args.start_ticks, args.end_ticks, args.delta_ticks)
        else:
            raise SystemExit("vocal-range operation must be copy, split, delete, or move")
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_split_vocal_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = split_vocal_clip_at(project, args.track, args.clip, args.split_ticks)
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_resize_vocal_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = resize_vocal_clip(project, args.track, args.clip, args.start_ticks, args.end_ticks)
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_set_vocal_clip_disabled(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = set_vocal_clip_disabled(project, args.track, args.clip, args.disabled)
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_copy_vocal_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        emit(copy_vocal_clip(project, args.track, args.clip))
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc


def cmd_paste_vocal_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = paste_vocal_clip(project, args.track, json_payload(args.clipboard_json), args.start_ticks)
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_duplicate_vocal_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = duplicate_vocal_clip(project, args.track, args.clip, args.start_ticks)
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_delete_vocal_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = delete_vocal_clip(project, args.track, args.clip)
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_move_vocal_ranges(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        track_ids = [item.strip() for item in str(args.track_ids).split(",") if item.strip()]
        result = move_vocal_note_ranges(project, track_ids, args.start_ticks, args.end_ticks, args.delta_ticks, getattr(args, "track_delta", 0))
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_paste_vocal_notes(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        notes = coerce_vocal_paste_notes(json_payload(args.notes_json))
        pasted = paste_vocal_notes(project, args.track, notes, args.start_ticks)
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit({"notes": [note.model_dump(mode="json") for note in pasted], "count": len(pasted)})


def cmd_paste_vocal_ranges(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        result = paste_vocal_note_ranges(project, json_payload(args.operations_json))
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit(result)


def cmd_delete_clip(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    if not editing.delete_audio_clip(project, args.track, args.clip):
        raise SystemExit("clip not found")
    save_and_notify(store, project)
    emit({"deleted": True, "clip": args.clip})


def cmd_set_master_volume(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        volume = set_project_master_volume(project, args.volume)
    except (TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit({"master_volume": volume})


def cmd_set_room_size(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    try:
        room_size = set_project_room_size(project, args.room_size)
    except (TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    save_and_notify(store, project)
    emit({"room_size": room_size})


def cmd_set_tempo(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    points = (
        json_payload(args.points_json)
        if args.points_json is not None
        else [point.model_dump(mode="python") for point in project.tempo_map if point.ticks > 0]
    )
    before = project.model_copy(deep=True)
    tempo_map = editing.set_tempo_map(project, args.bpm, points)
    retarget_warp_markers_for_tempo_change(before, project, DATA / "uploads")
    save_and_notify(store, project)
    emit({"bpm": project.bpm, "tempo_map": [point.model_dump(mode="json") for point in tempo_map]})


def cmd_set_signature(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    initial = {"numerator": args.numerator, "denominator": args.denominator} if args.numerator is not None or args.denominator is not None else None
    if initial:
        current = project.time_signature.model_dump()
        current.update({key: value for key, value in initial.items() if value is not None})
        initial = current
    points = (
        json_payload(args.points_json)
        if args.points_json is not None
        else [point.model_dump(mode="python") for point in project.signature_map if point.bar > 0]
    )
    signature_map = editing.set_signature_map(project, initial, points)
    save_and_notify(store, project)
    emit({
        "time_signature": project.time_signature.model_dump(mode="json"),
        "signature_map": [point.model_dump(mode="json") for point in signature_map],
    })


def voice_library() -> VoiceLibrary:
    return VoiceLibrary(DATA / "voices")


def cmd_list_voices(args) -> None:
    emit([voice.model_dump(mode="json") for voice in voice_library().list()])


def cmd_list_voice_library(args) -> None:
    emit(voice_library().library_payload())


def cmd_like_voice(args) -> None:
    voice_library().set_voice_like(args.voice, not args.unlike)
    emit(voice_library().library_payload())


def cmd_record_voice_use(args) -> None:
    voice_library().record_voice_use(args.voice)
    emit(voice_library().library_payload())


def cmd_import_voice(args) -> None:
    cleaned_name: str | None = None
    if args.name is not None:
        cleaned_name = str(args.name).strip()
        if not cleaned_name:
            raise ValueError("voice name must not be empty")
    path = Path(args.path)
    if not path.exists():
        raise FileNotFoundError(f"reference voice not found: {path}")
    library = voice_library()
    with path.open("rb") as stream:
        voice = library.create(path.name, stream)
    if cleaned_name is not None:
        try:
            voice = library.rename(voice.id, cleaned_name)
        except Exception:
            try:
                library.delete(voice.id)
            except Exception:
                pass
            raise
    notify_voice_library({"action": "created", "voice": voice.model_dump(mode="json")})
    emit(voice.model_dump(mode="json"))


def cmd_trim_voice(args) -> None:
    voice = voice_library().create_trimmed_copy(args.voice, args.start_seconds, args.end_seconds)
    notify_voice_library({"action": "created", "voice": voice.model_dump(mode="json")})
    emit(voice.model_dump(mode="json"))


def cmd_rename_voice(args) -> None:
    voice = voice_library().rename(args.voice, args.name)
    notify_voice_library({"action": "renamed", "voice": voice.model_dump(mode="json")})
    emit(voice.model_dump(mode="json"))


def cmd_delete_voice(args) -> None:
    store, _ = services()
    library = voice_library()
    try:
        result = delete_voice_with_project_cleanup(store, library, args.voice, unassign=args.unassign, publish_project=notify_web)
    except RuntimeError as exc:
        raise ValueError(str(exc) + "; pass --unassign to remove the assignment explicitly") from exc
    notify_voice_library({"action": "deleted", "voice_id": args.voice, "unassigned": result["unassigned"]})
    emit({"ok": True, **result})


def cmd_assign_voice(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    result = editing.assign_voice(project, args.track, args.voice_id, args.reference_voice)
    save_and_notify(store, project)
    emit(result)


def cmd_import_midi(args) -> None:
    store, _ = services()
    project = import_midi(Path(args.path), title=args.title, general_midi=getattr(args, "general", False))
    save_and_notify(store, project)
    emit(project.model_dump(mode="json"))


def cmd_import_vocal_midi(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    imported = import_midi(Path(args.path), title=Path(args.path).stem, split_polyphony=args.split_polyphony)
    result = place_imported_vocal_midi_project(project, imported, args.track or None, args.start_ticks)
    save_and_notify(store, project)
    emit({
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "track_results": result["track_results"],
        "vocal_tracks_imported": result["vocal_tracks_imported"],
        "vocal_notes_imported": result["vocal_notes_imported"],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    })


def cmd_import_musicxml_arrangement(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    imported = import_musicxml(Path(args.path), title=Path(args.path).stem, lyric_verse=args.lyric_verse)
    result = place_imported_musicxml_project(project, imported, args.track or None, args.start_ticks)
    save_and_notify(store, project)
    emit({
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


def parse_arrangement_score_path(path: Path, split_polyphony: bool = False):
    suffix = path.suffix.lower()
    if suffix in {".mid", ".midi"}:
        return "midi", import_midi(path, title=path.stem, split_polyphony=split_polyphony)
    if suffix in {".musicxml", ".xml", ".mxl"}:
        return "musicxml", import_musicxml(path, title=path.stem)
    if suffix == ".ufdata":
        return "ufdata", import_ufdata(path, title=path.stem)
    raise ValueError("score file batch supports only .mid/.midi/.musicxml/.xml/.mxl/.ufdata files")


def cmd_import_score_files(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    items = [parse_arrangement_score_path(Path(raw), args.split_polyphony) for raw in args.paths]
    result = place_imported_score_file_batch(project, items, None, args.start_ticks)
    save_and_notify(store, project)
    emit({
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


def cmd_import_musicxml(args) -> None:
    store, _ = services()
    project = import_musicxml(Path(args.path), title=args.title, mode=args.mode, lyric_verse=args.lyric_verse)
    save_and_notify(store, project)
    emit(project.model_dump(mode="json"))


def cmd_import_vocal_ufdata(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    imported = import_ufdata(Path(args.path), title=Path(args.path).stem)
    result = place_imported_vocal_midi_project(project, imported, args.track or None, args.start_ticks, source_format="Ufdata")
    save_and_notify(store, project)
    emit({
        "tracks": [track.model_dump(mode="json") for track in result["tracks"]],
        "track_results": result["track_results"],
        "vocal_tracks_imported": result["vocal_tracks_imported"],
        "vocal_notes_imported": result["vocal_notes_imported"],
        "ppq_scaled": result["ppq_scaled"],
        "tempo_map_imported": result["tempo_map_imported"],
    })


def cmd_import_ufdata(args) -> None:
    store, _ = services()
    project = import_ufdata(Path(args.path), title=args.title)
    save_and_notify(store, project)
    emit(project.model_dump(mode="json"))


def cmd_import_svp(args) -> None:
    store, _ = services()
    project = import_svp(Path(args.path), title=args.title)
    save_and_notify(store, project)
    emit(project.model_dump(mode="json"))


def cmd_system_diagnostics(_args) -> None:
    emit(collect_runtime_diagnostics(data_dir=DATA))


def cmd_diffsinger(args) -> None:
    _store, service = services()
    action = args.diffsinger_action
    if action == "list":
        emit({
            "voicebanks": [vb.to_dict() for vb in service.diffsinger_library.list_voicebanks()],
            "vocoders": [voc.to_dict() for voc in service.diffsinger_library.list_vocoders()],
            "status": service.diffsinger_engine.status(),
        })
        return
    if action == "catalog":
        emit({"items": service.catalog_installer.list_diffsinger_catalog()})
        return
    if action == "install":
        item = service.catalog_installer.get_item(args.item_id)
        if item.category not in {"diffsinger_voicebank", "diffsinger_vocoder"}:
            raise ValueError(f"Item {args.item_id} is not a DiffSinger voicebank or vocoder")
        res = service.catalog_installer.install_item(args.item_id, use_mirror=bool(args.use_mirror))
        emit(res)
        return
    if action == "import":
        emit(service.diffsinger_library.import_path(args.path, kind_hint=args.kind))
        return
    if action == "predict-pitch":
        emit(
            service.predict_vocal_ai_pitch(
                args.project,
                args.track,
                voicebank_id=args.voicebank_id,
                steps=args.steps,
                start_ticks=getattr(args, "start_ticks", None),
                end_ticks=getattr(args, "end_ticks", None),
            )
        )
        return
    if action == "bake-pitch":
        res = service.bake_predicted_pitch(
            args.project,
            args.track,
            voicebank_id=args.voicebank_id,
            steps=args.steps,
            start_ticks=getattr(args, "start_ticks", None),
            end_ticks=getattr(args, "end_ticks", None),
            recalculate=bool(getattr(args, "recalculate", False)),
        )
        notify_web(_store.get(args.project))
        emit({k: v for k, v in res.items() if k != "project"})
        return
    if action == "apply-phonemes":
        result = service.apply_predicted_phonemes(
            args.project,
            args.track,
            voicebank_id=args.voicebank_id,
            steps=args.steps,
        )
        notify_web(_store.get(args.project))
        emit(result)
        return
    if action == "voice-mix":
        track = service.set_diffsinger_voice_mix(
            args.project,
            args.track,
            json_payload(args.mix_json),
        )
        notify_web(_store.get(args.project))
        emit(track.model_dump(mode="json"))
        return
    raise ValueError(f"unsupported diffsinger action: {action}")


def cmd_soundfont(args) -> None:
    _store, service = services()
    action = args.soundfont_action
    if action == "list":
        emit({
            "fluidsynth": fluidsynth_status(),
            "catalog": service.catalog_installer.list_soundfont_catalog(),
        })
        return
    if action == "install":
        item = service.catalog_installer.get_item(args.item_id)
        if item.category != "gm_soundfont":
            raise ValueError(f"Item {args.item_id} is not a GM SoundFont catalog entry")
        res = service.catalog_installer.install_item(args.item_id)
        notify_soundfont_library({"action": "installed", "item_id": args.item_id})
        emit({**res, "fluidsynth": fluidsynth_status()})
        return
    raise ValueError(f"unsupported soundfont action: {action}")


def cmd_export_abc(args) -> None:
    store, _ = services()
    project = store.get(args.project)
    output, payload = export_abc_file(
        project,
        Path(args.output),
        track_id=args.track or None,
        include_chords=not args.no_chords,
        include_ins=bool(args.include_ins),
    )
    summary = {k: v for k, v in payload.items() if k != "abc"}
    summary.update({"output": str(output), "bytes": output.stat().st_size})
    emit(summary)


def cmd_flash(args) -> None:
    client = AceMusicFlashClient()
    action = args.flash_action
    if action == "status":
        emit(client.status(force=True))
        return
    if action == "wake":
        emit(client.wake(vram=vram_manager))
        return
    if action == "generate":
        store, service = services()
        project = store.get(args.project)
        started = start_flash_project_session(
            client,
            project,
            caption=args.caption,
            mode=args.mode,
            track_id=args.track or None,
            include_chords=not args.no_chords,
            include_ins=bool(args.include_ins),
            lyrics=args.lyrics,
            duration=args.duration,
            seed=args.seed,
            vram=vram_manager,
        )
        session = started["session"]
        session_id = str(session.get("session_id") or session.get("id") or "")
        out_path = Path(args.output) if args.output else (DATA / "exports" / f"flash_{session_id[:12]}.wav")
        completed = client.wait_and_download(session_id, out_path, fmt="wav")
        result_payload: dict[str, Any] = {
            "session": session,
            "result": completed,
            "meta": started.get("meta"),
        }
        if args.import_to_project:
            with project_mutation_lock(store, project.id):
                imported = import_flash_session_to_project(
                    client,
                    store,
                    service,
                    project.id,
                    session_id,
                    DATA / "uploads",
                    track_name=args.track_name or "",
                    split_stems=bool(args.split_stems),
                    extract_vocal_midi=bool(args.extract_vocal_midi),
                )
                save_and_notify(store, imported["project"])
            notify_media(core_media_entry(imported["audio_path"]), "created")
            result_payload["track"] = imported["track"].model_dump(mode="json")
            result_payload["clip"] = imported["clip"].model_dump(mode="json")
            if imported["separation_job"] is not None:
                sep_res = asyncio.run(service.run_separation(imported["separation_job"].id, imported["separation_job"].source_audio or ""))
                notify_web(store.get(project.id))
                result_payload["separation_job"] = render_job_payload(sep_res, service)
        emit(result_payload)
        return
    raise SystemExit(f"unsupported flash command: {action}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bdf-tool", description="BDF Studio atomic local CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list-projects")
    p.set_defaults(func=cmd_list_projects)

    p = sub.add_parser("get-project")
    p.add_argument("project")
    p.set_defaults(func=cmd_get_project)

    p = sub.add_parser("create-project")
    p.add_argument("--title", default="Untitled BDF Studio Project")
    p.set_defaults(func=cmd_create_project)

    p = sub.add_parser("save-midi-sample")
    p.add_argument("project")
    p.add_argument("clip")
    p.add_argument("--name", required=True)
    p.add_argument("--description", default="")
    p.add_argument("--tags", default="")
    p.set_defaults(func=cmd_save_midi_sample)

    p = sub.add_parser("save-vocal-sample")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.add_argument("--name", required=True)
    p.add_argument("--description", default="")
    p.add_argument("--tags", default="")
    p.set_defaults(func=cmd_save_vocal_sample)

    p = sub.add_parser("save-arrangement-sample")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("--start-ticks", type=int, required=True)
    p.add_argument("--end-ticks", type=int, required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--description", default="")
    p.add_argument("--tags", default="")
    p.set_defaults(func=cmd_save_arrangement_sample)

    p = sub.add_parser("save-audio-sample")
    p.add_argument("project")
    p.add_argument("clip")
    p.add_argument("--name", default="")
    p.add_argument("--description", default="")
    p.add_argument("--tags", default="")
    p.add_argument("--start-ticks", type=int, default=None)
    p.add_argument("--end-ticks", type=int, default=None)
    p.set_defaults(func=cmd_save_audio_sample)

    p = sub.add_parser("save-video-sample")
    p.add_argument("project")
    p.add_argument("--name", default="")
    p.add_argument("--description", default="")
    p.add_argument("--tags", default="")
    p.set_defaults(func=cmd_save_video_sample)

    p = sub.add_parser("insert-audio-sample")
    p.add_argument("project")
    p.add_argument("sample")
    p.add_argument("--start-ticks", type=int, required=True)
    p.add_argument("--target-track", default=None)
    p.set_defaults(func=cmd_insert_audio_sample)

    p = sub.add_parser("insert-video-sample")
    p.add_argument("project")
    p.add_argument("sample")
    p.add_argument("--start-ticks", type=int, required=True)
    p.set_defaults(func=cmd_insert_video_sample)

    p = sub.add_parser("list-samples")
    p.add_argument("--query", default="")
    p.set_defaults(func=cmd_list_samples)

    p = sub.add_parser("insert-sample")
    p.add_argument("project")
    p.add_argument("sample")
    p.add_argument("track")
    p.add_argument("--start-ticks", type=int, required=True)
    p.set_defaults(func=cmd_insert_sample)

    p = sub.add_parser("delete-sample")
    p.add_argument("sample")
    p.set_defaults(func=cmd_delete_sample)

    p = sub.add_parser("save-template")
    p.add_argument("project")
    p.add_argument("--name", required=True)
    p.add_argument("--description", default="")
    p.add_argument("--tags", default="")
    p.set_defaults(func=cmd_save_template)

    p = sub.add_parser("list-templates")
    p.add_argument("--query", default="")
    p.set_defaults(func=cmd_list_templates)

    p = sub.add_parser("instantiate-template")
    p.add_argument("template")
    p.add_argument("--title")
    p.set_defaults(func=cmd_instantiate_template)

    p = sub.add_parser("delete-template")
    p.add_argument("template")
    p.set_defaults(func=cmd_delete_template)

    p = sub.add_parser("export-template")
    p.add_argument("template")
    p.add_argument("target")
    p.set_defaults(func=cmd_export_template)

    p = sub.add_parser("import-template")
    p.add_argument("package")
    p.set_defaults(func=cmd_import_template)

    p = sub.add_parser("list-builtin-templates")
    p.set_defaults(func=cmd_list_builtin_templates)

    p = sub.add_parser("create-builtin-template")
    p.add_argument("template")
    p.add_argument("--title")
    p.add_argument("--locale", default=None)
    p.set_defaults(func=cmd_create_builtin_template)

    p = sub.add_parser("duplicate-project")
    p.add_argument("project")
    p.add_argument("--title")
    p.set_defaults(func=cmd_duplicate_project)

    p = sub.add_parser("organize-project")
    p.add_argument("project")
    p.add_argument("--pinned", choices=["true", "false"])
    p.add_argument("--tags", help="comma-separated project tags")
    p.add_argument("--folders", help="comma-separated project folders")
    p.set_defaults(func=cmd_organize_project)

    p = sub.add_parser("set-mv-style", help="patch the lyric-video (MV) scene: archetype, aspect, seed, palette, cover, ...")
    p.add_argument("project")
    p.add_argument("--style-json", required=True, help="MV scene patch JSON object or path")
    p.set_defaults(func=cmd_set_mv_style)

    p = sub.add_parser("mv-still", help="render lyric-video stills (PNG) at song times through the MV renderer")
    p.add_argument("project")
    p.add_argument("--at", required=True, help="comma-separated song times in seconds, e.g. 12.5,40")
    p.add_argument("--output-dir", required=True)
    p.add_argument("--style-json", default=None, help="optional unsaved MV scene patch to preview")
    p.set_defaults(func=cmd_mv_still)

    p = sub.add_parser("set-playback-loop")
    p.add_argument("project")
    p.add_argument("--start-ticks", type=int, default=None)
    p.add_argument("--end-ticks", type=int, default=None)
    enabled_group = p.add_mutually_exclusive_group()
    enabled_group.add_argument("--enabled", action="store_true", default=False, help="enable the stored or newly supplied playback loop")
    enabled_group.add_argument("--disabled", action="store_true", default=False, help="disable the stored or newly supplied playback loop")
    p.add_argument("--clear", action="store_true", help="remove the durable playback loop")
    p.set_defaults(func=cmd_set_playback_loop)

    p = sub.add_parser("delete-project")
    p.add_argument("project")
    p.set_defaults(func=cmd_delete_project)

    p = sub.add_parser("add-track")
    p.add_argument("project")
    p.add_argument("--name", required=True)
    p.add_argument("--language", default="zh")
    p.add_argument("--type", choices=[item.value for item in TrackType], default=TrackType.VOCAL.value)
    p.add_argument("--vocal-engine", choices=["auto", "soulx", "diffsinger"], default="auto")
    p.add_argument("--diffsinger-voicebank-id", default="")
    p.add_argument("--diffsinger-vocoder-id", default="")
    p.add_argument("--diffsinger-language", default="")
    p.add_argument("--diffsinger-steps", type=int, default=None)
    p.add_argument("--diffsinger-quality", choices=["draft", "balanced", "hq"], default=None)
    p.add_argument("--diffsinger-depth", type=float, default=1.0)
    p.set_defaults(func=cmd_add_track)

    p = sub.add_parser("update-track")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("patch_json", nargs="?", default="{}")
    p.add_argument("--vocal-engine", choices=["auto", "soulx", "diffsinger"], default=None)
    p.add_argument("--diffsinger-voicebank-id", default=None)
    p.add_argument("--diffsinger-vocoder-id", default=None)
    p.add_argument("--diffsinger-language", default=None)
    p.add_argument("--diffsinger-steps", type=int, default=None)
    p.add_argument("--diffsinger-quality", choices=["draft", "balanced", "hq"], default=None)
    p.add_argument("--diffsinger-depth", type=float, default=None)
    p.set_defaults(func=cmd_update_track)

    p = sub.add_parser("create-bus")
    p.add_argument("project")
    p.add_argument("--name", default=None)
    p.add_argument("--color", default=None)
    p.set_defaults(func=cmd_create_bus)

    p = sub.add_parser("update-bus")
    p.add_argument("project")
    p.add_argument("bus")
    p.add_argument("patch_json")
    p.set_defaults(func=cmd_update_bus)

    p = sub.add_parser("delete-bus")
    p.add_argument("project")
    p.add_argument("bus")
    p.set_defaults(func=cmd_delete_bus)

    p = sub.add_parser("add-effect")
    p.add_argument("project")
    p.add_argument("target", help="track/bus id or master")
    p.add_argument("--type", default="eq3", choices=["eq3", "vocal_compressor", "studio_reverb", "vocal_deesser", "vocal_eq", "master_limiter"])
    p.set_defaults(func=cmd_add_effect)

    p = sub.add_parser("update-effect")
    p.add_argument("project")
    p.add_argument("target", help="track/bus id or master")
    p.add_argument("effect")
    p.add_argument("patch_json")
    p.set_defaults(func=cmd_update_effect)

    p = sub.add_parser("delete-effect")
    p.add_argument("project")
    p.add_argument("target", help="track/bus id or master")
    p.add_argument("effect")
    p.set_defaults(func=cmd_delete_effect)

    p = sub.add_parser("list-fx-library")
    p.set_defaults(func=cmd_list_fx_library)

    p = sub.add_parser("like-fx")
    p.add_argument("type", choices=["eq3", "vocal_compressor", "studio_reverb", "vocal_deesser", "vocal_eq", "master_limiter"])
    p.add_argument("--unlike", action="store_true")
    p.set_defaults(func=cmd_like_fx)

    p = sub.add_parser("save-fx-chain")
    p.add_argument("project")
    p.add_argument("target", help="track/bus id or master")
    p.add_argument("name")
    p.add_argument("--effect-ids", help="comma-separated selected effect ids; defaults to whole chain")
    p.set_defaults(func=cmd_save_fx_chain)

    p = sub.add_parser("apply-fx-chain")
    p.add_argument("project")
    p.add_argument("target", help="track/bus id or master")
    p.add_argument("chain")
    p.set_defaults(func=cmd_apply_fx_chain)

    p = sub.add_parser("rename-fx-chain")
    p.add_argument("chain")
    p.add_argument("name")
    p.set_defaults(func=cmd_rename_fx_chain)

    p = sub.add_parser("delete-fx-chain")
    p.add_argument("chain")
    p.set_defaults(func=cmd_delete_fx_chain)

    p = sub.add_parser("vocal-doubles")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("--count", type=int, default=2)
    p.add_argument("--similarity", type=float, default=87.5)
    p.add_argument("--randomize-user-pitch", action="store_true")
    p.add_argument("--seed", type=int)
    p.set_defaults(func=cmd_vocal_doubles)

    p = sub.add_parser("harmony-modes")
    p.set_defaults(func=cmd_harmony_modes)

    p = sub.add_parser("harmony")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("mode", choices=["third_up", "third_down", "fifth_up", "fifth_down", "octave_up", "octave_down"])
    p.add_argument("--delay-ticks", type=int, default=0)
    p.add_argument("--volume", type=float, default=0.65)
    p.add_argument("--scale-root", type=int, default=0)
    p.add_argument("--scale-type", default="major")
    p.add_argument("--name")
    p.set_defaults(func=cmd_harmony)

    p = sub.add_parser("pronunciation-candidates")
    p.add_argument("lyric")
    p.add_argument("language")
    p.set_defaults(func=cmd_pronunciation_candidates)

    p = sub.add_parser("apply-pronunciation")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("note")
    p.add_argument("syllable")
    p.set_defaults(func=cmd_apply_pronunciation)

    p = sub.add_parser("apply-manual-phonemes")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("note")
    p.add_argument("--symbols", required=True, help="whitespace-separated manual phoneme symbols")
    p.set_defaults(func=cmd_apply_manual_phonemes)

    p = sub.add_parser("reset-pronunciation")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("note")
    p.set_defaults(func=cmd_reset_pronunciation)

    p = sub.add_parser("duplicate-track")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("--name")
    p.set_defaults(func=cmd_duplicate_track)

    p = sub.add_parser("delete-track")
    p.add_argument("project")
    p.add_argument("track")
    p.set_defaults(func=cmd_delete_track)

    p = sub.add_parser("reorder-track")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("index", type=int)
    p.set_defaults(func=cmd_reorder_track)

    p = sub.add_parser("add-note")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("--start", type=int, required=True)
    p.add_argument("--duration", type=int, required=True)
    p.add_argument("--pitch", type=int, required=True)
    p.add_argument("--lyric", default="")
    p.add_argument("--velocity", type=int, default=90)
    p.set_defaults(func=cmd_add_note)

    p = sub.add_parser("validate")
    p.add_argument("project")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("transpose")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("semitones", type=int)
    p.set_defaults(func=cmd_transpose)

    p = sub.add_parser("ai-instrument")
    p.add_argument("operation", choices=["catalog", "create", "render"])
    p.add_argument("project", nargs="?", default="")
    p.add_argument("track", nargs="?", default="")
    p.add_argument("--instrument", default="violin")
    p.add_argument("--name", default=None)
    p.set_defaults(func=cmd_ai_instrument)

    p = sub.add_parser("instrument-unison")
    p.add_argument("project")
    p.add_argument("operation", choices=["configure", "add", "update", "duplicate", "delete", "reorder"])
    p.add_argument("track")
    p.add_argument("--enabled", type=lambda value: value.lower() in ("1", "true", "yes"), default=None)
    p.add_argument("--offset-ms", type=float, default=None)
    p.add_argument("--spread", type=float, default=None)
    p.add_argument("--instrument", default=None)
    p.add_argument("--gain", type=float, default=1.0)
    p.add_argument("--layer", default="")
    p.add_argument("--direction", type=int, default=1)
    p.add_argument("--patch-json", default="{}")
    p.set_defaults(func=cmd_instrument_unison)

    p = sub.add_parser("render-vocal")
    p.add_argument("project")
    p.add_argument("track")
    p.set_defaults(func=cmd_render_vocal)

    p = sub.add_parser("get-rendered-f0")
    p.add_argument("project")
    p.add_argument("track")
    p.set_defaults(func=cmd_get_rendered_f0)

    p = sub.add_parser("vocal2bgm")
    p.add_argument("project")
    p.add_argument("source_audio", nargs="?", default=None, help="source audio file; optional when --track names a rendered vocal track")
    p.add_argument("--track", default=None, help="rendered vocal track to use as project-aware input")
    p.add_argument("--clip-id", default=None, help="arrangement clip whose visible segment is the input")
    p.add_argument("--caption", default="professional instrumental accompaniment")
    p.add_argument("--tracks", default=None, help="comma-separated ACE-Step accompaniment tracks (drums,bass,keyboard,guitar,strings,synth,...)")
    p.set_defaults(func=cmd_vocal2bgm)

    p = sub.add_parser("instrument-layer")
    p.add_argument("project")
    p.add_argument("--track", default=None, help="rendered vocal track to use as project-aware input")
    p.add_argument("--clip-id", default=None, help="arrangement clip whose visible segment is the input")
    p.add_argument("--source-audio", default=None)
    p.add_argument("--music-track", required=True, help="ACE-Step lego track, e.g. drums/bass/guitar/keyboard/strings/synth/vocals/backing_vocals")
    p.add_argument("--lyrics", default="", help="required for vocals/backing_vocals lego layers; rejected for instrumental layers")
    p.add_argument("--caption", default="musically coherent instrument layer")
    p.add_argument("--start-s", type=float, default=None, help="optional arrangement time-selection start in seconds; must lie inside the source clip")
    p.add_argument("--end-s", type=float, default=None, help="optional arrangement time-selection end in seconds; output is placed at the selection start")
    p.set_defaults(func=cmd_instrument_layer)

    p = sub.add_parser("add-layer-candidates")
    p.add_argument("project")
    p.add_argument("--layer-type", required=True, help="backing_vocals, drums, bass, guitar, strings, synth, or custom")
    p.add_argument("--custom-instrument", default="", help="required when --layer-type custom")
    p.add_argument("--caption", required=True, help="short style caption for the generated layer")
    p.add_argument("--lyrics", default="", help="optional backing-vocal reference lyrics; blank derives overlapping vocal-note lyrics")
    p.add_argument("--start-s", type=float, required=True)
    p.add_argument("--end-s", type=float, required=True)
    p.add_argument("--full-project-context", action="store_true", help="condition on the full master mixture and generate only the selected region")
    p.add_argument("--candidates", type=int, default=1, help="number of independent candidate generations (1-4)")
    p.set_defaults(func=cmd_add_layer_candidates)

    p = sub.add_parser("commit-add-layer")
    p.add_argument("job", help="completed add_layer candidate job id")
    p.set_defaults(func=cmd_commit_add_layer)

    p = sub.add_parser("extract-stem")
    p.add_argument("project")
    p.add_argument("--track", default=None, help="rendered vocal track to use as project-aware input")
    p.add_argument("--clip-id", default=None, help="arrangement clip whose visible segment is the input")
    p.add_argument("--source-audio", default=None)
    p.add_argument("--music-track", required=True, help="ACE-Step extraction stem, including vocals/backing_vocals or an instrument family")
    p.set_defaults(func=cmd_extract_stem)

    p = sub.add_parser("cover")
    p.add_argument("project")
    p.add_argument("--track", default=None, help="rendered vocal track to use as project-aware input")
    p.add_argument("--clip-id", default=None, help="arrangement clip whose visible segment is the input")
    p.add_argument("--source-audio", default=None)
    p.add_argument("--caption", required=True, help="target cover style")
    p.add_argument("--cover-strength", type=float, default=1.0, help="source influence strength 0.0-1.0")
    p.add_argument("--lyrics", default="", help="optional target lyrics for cover conditioning; blank remains instrumental")
    p.set_defaults(func=cmd_cover)

    p = sub.add_parser("text2music")
    p.add_argument("project")
    p.add_argument("--caption", required=True)
    p.add_argument("--duration", type=float, required=True, help="duration in seconds, 1-180")
    p.add_argument("--start-ticks", type=int, default=0, help="arrangement insertion position")
    p.add_argument("--lyrics", default="", help="optional lyrics for a lyric-guided ACE-Step song; omit or use [Instrumental] for instrumental output")
    p.set_defaults(func=cmd_text2music)

    p = sub.add_parser("list-sound-pool")
    p.add_argument("project")
    p.set_defaults(func=cmd_list_sound_pool)

    p = sub.add_parser("rename-sound-pool-entry")
    p.add_argument("project")
    p.add_argument("entry")
    p.add_argument("--name", required=True)
    p.set_defaults(func=cmd_rename_sound_pool_entry)

    p = sub.add_parser("delete-sound-pool-entry")
    p.add_argument("project")
    p.add_argument("entry")
    p.set_defaults(func=cmd_delete_sound_pool_entry)

    p = sub.add_parser("place-sound-pool-entry")
    p.add_argument("project")
    p.add_argument("entry")
    p.add_argument("--start-ticks", type=int, required=True)
    p.add_argument("--target-track", default=None)
    p.set_defaults(func=cmd_place_sound_pool_entry)

    p = sub.add_parser("sound-generate")
    p.add_argument("project")
    p.add_argument("--start", type=float, required=True, help="arrangement selection start in seconds")
    p.add_argument("--end", type=float, required=True, help="arrangement selection end in seconds; length must be 1-120 seconds")
    p.add_argument("--prompt", required=True, help="sound effect, ambience, or texture prompt")
    p.add_argument("--reference-audio", default=None, help="optional single reference audio file up to 30 seconds/10 MB; real generated audio is looped or trimmed to the exact selection duration")
    p.add_argument("--pitch", type=float, default=0.0, help="post-generation pitch shift in semitones, -12 to +12")
    p.add_argument("--loudness", type=float, default=1.0, help="post-generation loudness scale, x0.5 to x2")
    p.add_argument("--loop-ready", action="store_true", help="quantize the selection up to whole beats and self-crossfade the generated tail for seamless looping")
    p.add_argument("--loop-crossfade-ms", type=float, default=250.0, help="loop-ready head/tail self-crossfade length in milliseconds, 10-2000")
    p.set_defaults(func=cmd_sound_generate)

    p = sub.add_parser("parse-speech-storyboard")
    p.add_argument("project")
    p.add_argument("--script", required=True, help="speech script; explicit @piper-voice mentions switch speakers")
    p.add_argument("--voice", default="en_US-lessac-medium", help="default curated Piper voice id")
    p.set_defaults(func=cmd_parse_speech_storyboard)

    p = sub.add_parser("get-speech-storyboard")
    p.add_argument("project")
    p.set_defaults(func=cmd_get_speech_storyboard)

    p = sub.add_parser("set-speech-storyboard")
    p.add_argument("project")
    p.add_argument("--rows-json", required=True, help="storyboard row JSON array or path")
    p.set_defaults(func=cmd_set_speech_storyboard)

    p = sub.add_parser("speech-preview-line")
    p.add_argument("project")
    p.add_argument("--text", required=True)
    p.add_argument("--voice", default="en_US-lessac-medium")
    p.add_argument("--speed", type=float, default=1.0)
    p.add_argument("--pitch", type=float, default=0.0)
    p.add_argument("--output", required=True)
    p.set_defaults(func=cmd_speech_preview_line)

    p = sub.add_parser("speech-generate")
    p.add_argument("project")
    p.add_argument("--start-ticks", type=int, required=True, help="arrangement playhead insertion tick")
    p.add_argument("--script", default="", help="speech script; explicit @piper-voice mentions switch speakers")
    p.add_argument("--rows-json", default="", help="optional explicit validated storyboard row JSON array or path")
    p.add_argument("--voice", default="en_US-lessac-medium", help="default curated Piper voice id")
    p.add_argument("--speed", type=float, default=1.0, help="speech speed scale x0.5 to x2")
    p.add_argument("--pitch", type=float, default=0.0, help="post-generation pitch shift in semitones, -12 to +12")
    p.add_argument("--loudness", type=float, default=1.0, help="post-generation loudness scale, x0.5 to x2")
    p.set_defaults(func=cmd_speech_generate)

    p = sub.add_parser("get-video-composer")
    p.add_argument("project")
    p.set_defaults(func=cmd_get_video_composer)

    p = sub.add_parser("create-video-composer-session")
    p.add_argument("project")
    p.add_argument("--title", default="")
    p.set_defaults(func=cmd_create_video_composer_session)

    p = sub.add_parser("video-compose")
    p.add_argument("project")
    p.add_argument("--prompt", required=True, help="creative direction for the real ACE-Step music cue")
    p.add_argument("--session-id", default="", help="existing Video Composer session to continue; omitted creates a new session")
    p.add_argument("--session-title", default="", help="title when creating a new session")
    p.add_argument("--use-loop", action="store_true", help="score the saved loop/time range instead of the full video")
    p.add_argument("--backend", choices=["auto", "acestep", "flash"], default="auto", help="scoring backend: auto prefers running local Flash, or choose acestep/flash explicitly")
    p.set_defaults(func=cmd_video_compose)

    p = sub.add_parser("analyze-music-enhancement")
    p.add_argument("project")
    p.add_argument("--start", type=float, required=True)
    p.add_argument("--end", type=float, required=True)
    p.set_defaults(func=cmd_analyze_music_enhancement)

    p = sub.add_parser("music-enhance")
    p.add_argument("project")
    p.add_argument("--start", type=float, required=True)
    p.add_argument("--end", type=float, required=True)
    p.add_argument("--caption", required=True, help="editable target style for the enhanced selection")
    p.add_argument("--lyrics", default="", help="optional target lyrics; blank remains instrumental")
    p.add_argument("--consistency", type=float, default=None, help="consistency with selection mapped to ACE-Step cover strength, 0-1")
    p.add_argument("--key", default="", help="optional key override such as 'C major' or 'F# minor'; blank uses real chroma detection when confident")
    p.add_argument("--music-backend", choices=["auto", "acestep", "flash"], default="auto", help="generation backend (acestep cover or local Flash score/prompt)")
    p.set_defaults(func=cmd_music_enhance)

    p = sub.add_parser("commit-enhancement")
    p.add_argument("job")
    p.add_argument("--placement", choices=["new_track", "replace"], default="new_track", help="new_track places a non-destructive comparison track; replace atomically replaces the original selection content")
    p.set_defaults(func=cmd_commit_enhancement)

    p = sub.add_parser("repaint")
    p.add_argument("project")
    p.add_argument("source_audio")
    p.add_argument("--track", default=None)
    p.add_argument("--start", type=float, required=True)
    p.add_argument("--end", type=float, required=True)
    p.add_argument("--clip-id", default=None, help="exact arrangement clip id when several clips use the same source")
    p.add_argument("--caption", default="")
    p.add_argument("--lyrics", default="", help="optional target lyrics for repaint conditioning; blank keeps the existing instrumental behavior")
    p.add_argument("--repaint-strength", type=float, default=None, help="ACE-Step balanced repaint consistency: 0 aggressive, 1 conservative")
    p.set_defaults(func=cmd_repaint)

    p = sub.add_parser("separate")
    p.add_argument("project")
    p.add_argument("source_audio", nargs="?", default=None)
    p.add_argument("--clip-id", default=None, help="arrangement clip whose visible segment is the separation input")
    p.add_argument("--track", default=None)
    p.set_defaults(func=cmd_separate)

    p = sub.add_parser("svc")
    p.add_argument("project")
    p.add_argument("source_audio")
    p.add_argument("reference_voice")
    p.add_argument("--clip-id", default=None, help="arrangement clip whose visible segment is the conversion input")
    p.add_argument("--track", default=None)
    p.add_argument("--pitch-shift", type=int, default=0, help="manual SVC transposition in semitones (-24..24); zero preserves source key")
    p.add_argument("--auto-shift", action="store_true", help="automatically match reference/source median pitch when manual shift is zero")
    p.set_defaults(func=cmd_svc)

    p = sub.add_parser("list-render-jobs")
    p.set_defaults(func=cmd_list_render_jobs)

    p = sub.add_parser("get-render-job")
    p.add_argument("job")
    p.set_defaults(func=cmd_get_render_job)

    p = sub.add_parser("cancel-render-job")
    p.add_argument("job")
    p.set_defaults(func=cmd_cancel_render_job)

    p = sub.add_parser("batch-add-notes")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("notes_json")
    p.set_defaults(func=cmd_batch_add_notes)

    p = sub.add_parser("update-note")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("note")
    p.add_argument("patch_json")
    p.set_defaults(func=cmd_update_note)

    p = sub.add_parser("list-media")
    p.set_defaults(func=cmd_list_media)

    p = sub.add_parser("list-smart-collections")
    p.set_defaults(func=cmd_list_smart_collections)

    p = sub.add_parser("save-smart-collection")
    p.add_argument("name")
    p.add_argument("rules_json", help='JSON list such as [{"field":"duration_seconds","operator":"gte","value":"60"}]')
    p.add_argument("--match", choices=["all", "any"], default="all")
    p.add_argument("--collection-id", help="update an existing smart collection")
    p.set_defaults(func=cmd_save_smart_collection)

    p = sub.add_parser("delete-smart-collection")
    p.add_argument("collection_id")
    p.set_defaults(func=cmd_delete_smart_collection)

    p = sub.add_parser("filter-media-smart-collection")
    p.add_argument("collection_id")
    p.set_defaults(func=cmd_filter_media_smart_collection)

    p = sub.add_parser("import-audio-files")
    p.add_argument("project")
    p.add_argument("paths", nargs="+")
    p.add_argument("--start-ticks", type=int, default=0)
    p.add_argument("--track-id")
    p.set_defaults(func=cmd_import_audio_files)

    p = sub.add_parser("import-arrangement-files")
    p.add_argument("project")
    p.add_argument("paths", nargs="+")
    p.add_argument("--start-ticks", type=int, default=0)
    p.add_argument("--split-polyphony", action="store_true")
    p.set_defaults(func=cmd_import_arrangement_files)

    p = sub.add_parser("place-media-clip")
    p.add_argument("project")
    p.add_argument("media_name")
    p.add_argument("--start-ticks", type=int, default=0)
    p.add_argument("--track-id")
    p.set_defaults(func=cmd_place_media_clip)

    p = sub.add_parser("organize-media")
    p.add_argument("media_name")
    p.add_argument("--display-name", default=None)
    p.add_argument("--tags", default=None, help="comma-separated media tags; explicit empty string clears tags")
    p.add_argument("--folders", default=None, help="comma-separated media folders; explicit empty string clears folders")
    p.set_defaults(func=cmd_organize_media)

    p = sub.add_parser("rename-media")
    p.add_argument("media_name")
    p.add_argument("display_name", nargs="?", default="")
    p.set_defaults(func=cmd_rename_media)

    p = sub.add_parser("delete-media")
    p.add_argument("media_name")
    p.set_defaults(func=cmd_delete_media)

    p = sub.add_parser("split-note")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("note")
    p.add_argument("split_ticks", type=int)
    p.set_defaults(func=cmd_split_note)

    p = sub.add_parser("insert-melisma")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("note")
    p.add_argument("start_ticks", type=int)
    p.add_argument("duration_ticks", type=int)
    p.add_argument("pitch", type=int)
    p.set_defaults(func=cmd_insert_melisma)

    p = sub.add_parser("merge-notes")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("note_ids_json")
    p.set_defaults(func=cmd_merge_notes)

    p = sub.add_parser("ripple-delete-range")
    p.add_argument("project")
    p.add_argument("start_ticks", type=int)
    p.add_argument("end_ticks", type=int)
    p.set_defaults(func=cmd_ripple_delete_range)

    p = sub.add_parser("delete-note")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("note")
    p.set_defaults(func=cmd_delete_note)

    p = sub.add_parser("set-expression")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("lane", choices=sorted(editing.AUTOMATION_KEYS))
    p.add_argument("points_json")
    p.set_defaults(func=cmd_set_expression)

    p = sub.add_parser("upsert-breath")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("breath_json")
    p.add_argument("--breath-id")
    p.set_defaults(func=cmd_upsert_breath)

    p = sub.add_parser("delete-breath")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("breath")
    p.set_defaults(func=cmd_delete_breath)

    p = sub.add_parser("set-clip-color")
    p.add_argument("project")
    p.add_argument("clip")
    p.add_argument("--color", default="")
    p.set_defaults(func=cmd_set_clip_color)

    p = sub.add_parser("upsert-clip")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip_json")
    p.add_argument("--clip-id")
    p.set_defaults(func=cmd_upsert_clip)

    p = sub.add_parser("consolidate-clips")
    p.add_argument("project")
    p.add_argument("track", help="compatibility anchor track id; selection is still resolved project-wide")
    p.add_argument("clip_ids", help="comma-separated clip ids; ids may span audio/accompaniment tracks")
    p.set_defaults(func=cmd_consolidate_clips)

    p = sub.add_parser("bounce-in-place")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("--clip", help="optional source clip id; omit to bounce the whole track")
    p.add_argument("--destination", choices=["replace", "new_track"], default="replace")
    p.set_defaults(func=cmd_bounce_in_place)

    p = sub.add_parser("freeze-track")
    p.add_argument("project")
    p.add_argument("track")
    p.set_defaults(func=cmd_freeze_track)

    p = sub.add_parser("unfreeze-track")
    p.add_argument("project")
    p.add_argument("track")
    p.set_defaults(func=cmd_unfreeze_track)

    p = sub.add_parser("process-clip")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.add_argument("operation", choices=["analyze_tempo", "normalize", "reverse", "pitch_shift", "formant_shift", "time_stretch", "align_tempo"])
    p.add_argument("--pitch-semitones", type=float, default=0.0)
    p.add_argument("--formant-semitones", type=float, default=0.0)
    p.add_argument("--tempo-factor", type=float)
    p.set_defaults(func=cmd_process_clip)

    p = sub.add_parser("set-clip-bpm")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.add_argument("--bpm", type=float)
    p.add_argument("--clear", action="store_true")
    p.set_defaults(func=cmd_set_clip_bpm)

    p = sub.add_parser("warp-clip")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.add_argument("--enabled", action="store_true", default=None)
    p.add_argument("--disabled", action="store_true")
    p.add_argument("--markers-json")
    p.add_argument("--sync-project", action="store_true")
    p.add_argument("--mode", choices=["crisp", "mixed", "smooth"])
    p.add_argument("--set-clip-start", type=float, metavar="TARGET_SECONDS")
    p.add_argument("--slide", type=float, metavar="SECONDS")
    p.add_argument("--reset", action="store_true")
    p.set_defaults(func=cmd_warp_clip)

    p = sub.add_parser("clip-vocal-to-midi")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.set_defaults(func=cmd_clip_vocal_to_midi)

    p = sub.add_parser("delete-clip")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.set_defaults(func=cmd_delete_clip)

    p = sub.add_parser("vocal-range")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("operation", choices=["copy", "split", "delete", "move"])
    p.add_argument("start_ticks", type=int)
    p.add_argument("end_ticks", type=int)
    p.add_argument("--delta-ticks", type=int, default=0)
    p.set_defaults(func=cmd_vocal_range)

    p = sub.add_parser("split-vocal-clip")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.add_argument("split_ticks", type=int)
    p.set_defaults(func=cmd_split_vocal_clip)

    p = sub.add_parser("set-vocal-clip-disabled")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.add_argument("disabled", type=lambda value: value.lower() in {"1", "true", "yes", "on"})
    p.set_defaults(func=cmd_set_vocal_clip_disabled)

    p = sub.add_parser("resize-vocal-clip")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.add_argument("start_ticks", type=int)
    p.add_argument("end_ticks", type=int)
    p.set_defaults(func=cmd_resize_vocal_clip)

    p = sub.add_parser("copy-vocal-clip")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.set_defaults(func=cmd_copy_vocal_clip)

    p = sub.add_parser("paste-vocal-clip")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clipboard_json")
    p.add_argument("start_ticks", type=int)
    p.set_defaults(func=cmd_paste_vocal_clip)

    p = sub.add_parser("duplicate-vocal-clip")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.add_argument("--start-ticks", type=int)
    p.set_defaults(func=cmd_duplicate_vocal_clip)

    p = sub.add_parser("delete-vocal-clip")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("clip")
    p.set_defaults(func=cmd_delete_vocal_clip)

    p = sub.add_parser("move-vocal-ranges")
    p.add_argument("project")
    p.add_argument("track_ids")
    p.add_argument("start_ticks", type=int)
    p.add_argument("end_ticks", type=int)
    p.add_argument("delta_ticks", type=int)
    p.add_argument("--track-delta", type=int, default=0)
    p.set_defaults(func=cmd_move_vocal_ranges)

    p = sub.add_parser("paste-vocal-notes")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("notes_json")
    p.add_argument("start_ticks", type=int)
    p.set_defaults(func=cmd_paste_vocal_notes)

    p = sub.add_parser("paste-vocal-ranges")
    p.add_argument("project")
    p.add_argument("operations_json")
    p.set_defaults(func=cmd_paste_vocal_ranges)

    p = sub.add_parser("delete-clip-range")
    p.add_argument("project")
    p.add_argument("start_ticks", type=int)
    p.add_argument("end_ticks", type=int)
    p.set_defaults(func=cmd_delete_clip_time_range)

    p = sub.add_parser("split-clip-range")
    p.add_argument("project")
    p.add_argument("start_ticks", type=int)
    p.add_argument("end_ticks", type=int)
    p.set_defaults(func=cmd_split_clip_time_range)

    p = sub.add_parser("move-clip-range")
    p.add_argument("project")
    p.add_argument("start_ticks", type=int)
    p.add_argument("end_ticks", type=int)
    p.add_argument("delta_ticks", type=int)
    p.set_defaults(func=cmd_move_clip_time_range)

    p = sub.add_parser("move-arrangement-range")
    p.add_argument("project")
    p.add_argument("media_track_ids")
    p.add_argument("vocal_track_ids")
    p.add_argument("start_ticks", type=int)
    p.add_argument("end_ticks", type=int)
    p.add_argument("delta_ticks", type=int)
    p.add_argument("--track-delta", type=int, default=0)
    p.set_defaults(func=cmd_move_arrangement_range)


    p = sub.add_parser("duplicate-arrangement-range")
    p.add_argument("project")
    p.add_argument("media_track_ids")
    p.add_argument("vocal_track_ids")
    p.add_argument("start_ticks", type=int)
    p.add_argument("end_ticks", type=int)
    p.set_defaults(func=cmd_duplicate_arrangement_range)

    p = sub.add_parser("paste-arrangement-range")
    p.add_argument("project")
    p.add_argument("clipboard_json")
    p.add_argument("cursor_ticks", type=int)
    p.set_defaults(func=cmd_paste_arrangement_range)

    p = sub.add_parser("set-clip-range-disabled")
    p.add_argument("project")
    p.add_argument("start_ticks", type=int)
    p.add_argument("end_ticks", type=int)
    p.add_argument("--enable", action="store_true", help="activate instead of deactivate the selected pieces")
    p.set_defaults(func=cmd_set_clip_time_range_disabled)

    p = sub.add_parser("set-master-volume")
    p.add_argument("project")
    p.add_argument("volume", type=float)
    p.set_defaults(func=cmd_set_master_volume)


    p = sub.add_parser("set-room-size")
    p.add_argument("project")
    p.add_argument("room_size", choices=["studio_8", "choir_16", "church_30"])
    p.set_defaults(func=cmd_set_room_size)

    p = sub.add_parser("set-tempo")
    p.add_argument("project")
    p.add_argument("--bpm", type=float)
    p.add_argument("--points-json")
    p.set_defaults(func=cmd_set_tempo)

    p = sub.add_parser("set-signature")
    p.add_argument("project")
    p.add_argument("--numerator", type=int)
    p.add_argument("--denominator", type=int)
    p.add_argument("--points-json")
    p.set_defaults(func=cmd_set_signature)

    p = sub.add_parser("list-voices")
    p.set_defaults(func=cmd_list_voices)

    p = sub.add_parser("list-voice-library")
    p.set_defaults(func=cmd_list_voice_library)

    p = sub.add_parser("like-voice")
    p.add_argument("voice")
    p.add_argument("--unlike", action="store_true")
    p.set_defaults(func=cmd_like_voice)

    p = sub.add_parser("record-voice-use")
    p.add_argument("voice")
    p.set_defaults(func=cmd_record_voice_use)

    p = sub.add_parser("import-voice")
    p.add_argument("path")
    p.add_argument("--name")
    p.set_defaults(func=cmd_import_voice)

    p = sub.add_parser("trim-voice")
    p.add_argument("voice")
    p.add_argument("start_seconds", type=float)
    p.add_argument("end_seconds", type=float)
    p.set_defaults(func=cmd_trim_voice)

    p = sub.add_parser("rename-voice")
    p.add_argument("voice")
    p.add_argument("name")
    p.set_defaults(func=cmd_rename_voice)

    p = sub.add_parser("delete-voice")
    p.add_argument("voice")
    p.add_argument("--unassign", action="store_true", help="explicitly clear project assignments before deleting")
    p.set_defaults(func=cmd_delete_voice)

    p = sub.add_parser("assign-voice")
    p.add_argument("project")
    p.add_argument("track")
    p.add_argument("voice_id")
    p.add_argument("--reference-voice")
    p.set_defaults(func=cmd_assign_voice)

    p = sub.add_parser("chord-track")
    p.add_argument("project")
    p.add_argument("operation", choices=["configure", "create", "insert", "update", "resize-chord", "resize-clip", "loops", "move", "duplicate", "delete-clip"])
    p.add_argument("--start-ticks", type=int, default=None)
    p.add_argument("--visible", type=lambda value: value.lower() in ("1", "true", "yes"), default=None)
    p.add_argument("--mute", type=lambda value: value.lower() in ("1", "true", "yes"), default=None)
    p.add_argument("--volume", type=float, default=None)
    p.add_argument("--clip", default="")
    p.add_argument("--chord", default="")
    p.add_argument("--after", default=None)
    p.add_argument("--root", type=int, default=None)
    p.add_argument("--quality", default=None)
    p.add_argument("--bass-pc", type=int, default=None)
    p.add_argument("--duration-ticks", type=int, default=0)
    p.add_argument("--loop-count", type=int, default=0)
    p.set_defaults(func=cmd_chord_track)

    p = sub.add_parser("midi-clip")
    p.add_argument("project")
    p.add_argument("operation", choices=["create-track", "create", "update", "notes", "controllers", "split", "duplicate", "paste", "move", "import", "delete"])
    p.add_argument("--name", default="MIDI Clip")
    p.add_argument("--track", default="")
    p.add_argument("--clip", default="")
    p.add_argument("--start-ticks", type=int, default=0)
    p.add_argument("--split-ticks", type=int, default=None)
    p.add_argument("--duration-ticks", type=int, default=0)
    p.add_argument("--patch-json", default="{}")
    p.add_argument("--notes-json", default="[]")
    p.add_argument("--controller", default="pitch_bend")
    p.add_argument("--points-json", default="[]")
    p.add_argument("--path", default="")
    p.set_defaults(func=cmd_midi_clip)

    p = sub.add_parser("video-track")
    p.add_argument("project")
    p.add_argument("operation", choices=["configure", "import", "replace", "update", "detach-audio", "reattach-audio"])
    p.add_argument("--path", default="")
    p.add_argument("--start-ticks", type=int, default=0)
    p.add_argument("--visible", type=lambda value: value.lower() in ("1", "true", "yes"), default=None)
    p.add_argument("--mute", type=lambda value: value.lower() in ("1", "true", "yes"), default=None)
    p.add_argument("--solo", type=lambda value: value.lower() in ("1", "true", "yes"), default=None)
    p.add_argument("--volume", type=float, default=None)
    p.add_argument("--patch-json", default="{}")
    p.add_argument("--scale", type=float, default=None, help="non-destructive video picture scale 0.25-4.0")
    p.add_argument("--offset-x", type=float, default=None, help="normalized horizontal picture translation in [-1,1]")
    p.add_argument("--offset-y", type=float, default=None, help="normalized vertical picture translation in [-1,1]")
    p.add_argument("--fade-in-ms", type=int, default=None, help="visual picture fade-in duration in milliseconds")
    p.add_argument("--fade-out-ms", type=int, default=None, help="visual picture fade-out duration in milliseconds")
    p.set_defaults(func=cmd_video_track)

    p = sub.add_parser("plugins")
    p.add_argument("operation", choices=["capabilities", "scan", "add-effect", "set-parameter"])
    p.add_argument("arguments", nargs="*")
    p.add_argument("--path", dest="scan_paths", action="append", default=[])
    p.add_argument("--owner", choices=["track", "bus", "master"], default="master")
    p.add_argument("--owner-id", default="")
    p.add_argument("--plugin-name", default="")
    p.set_defaults(func=cmd_plugins)

    p = sub.add_parser("unison")
    p.add_argument("project")
    p.add_argument("operation", choices=["configure", "add", "update", "duplicate", "delete", "reorder"])
    p.add_argument("--track", required=True)
    p.add_argument("--enabled", type=lambda value: value.lower() in ("1", "true", "yes"), default=None)
    p.add_argument("--offset-ms", type=float, default=None)
    p.add_argument("--spread", type=float, default=None)
    p.add_argument("--voice-id", default="zero-shot-reference")
    p.add_argument("--reference-voice-path", default=None)
    p.add_argument("--gain", type=float, default=1.0)
    p.add_argument("--unison-voice", default="")
    p.add_argument("--patch-json", default="{}")
    p.add_argument("--direction", type=int, default=1)
    p.set_defaults(func=cmd_unison)

    p = sub.add_parser("unison-preset")
    p.add_argument("operation", choices=["list", "save", "apply", "update", "delete"])
    p.add_argument("--project", dest="project_id", default="")
    p.add_argument("--preset-id", default="")
    p.add_argument("--track", default="")
    p.add_argument("--name", default=None)
    p.add_argument("--tags", default=None, help="comma-separated local preset tags")
    p.add_argument("--language", default=None)
    p.set_defaults(func=cmd_unison_preset)

    p = sub.add_parser("instrument-unison-preset")
    p.add_argument("operation", choices=["list", "save", "apply", "update", "delete"])
    p.add_argument("--project", dest="project_id", default="")
    p.add_argument("--track", default="")
    p.add_argument("--preset-id", default="")
    p.add_argument("--name", default=None)
    p.add_argument("--tags", default=None)
    p.set_defaults(func=cmd_instrument_unison_preset)

    p = sub.add_parser("import-audio")
    p.add_argument("path")
    p.add_argument("--title")
    p.set_defaults(func=cmd_import_audio)

    p = sub.add_parser("import-midi")
    p.add_argument("path")
    p.add_argument("--title")
    p.add_argument("--general", action="store_true")
    p.set_defaults(func=cmd_import_midi)

    p = sub.add_parser("import-vocal-midi")
    p.add_argument("project")
    p.add_argument("path")
    p.add_argument("--track", default="")
    p.add_argument("--start-ticks", type=int, default=0)
    p.add_argument("--split-polyphony", action="store_true")
    p.set_defaults(func=cmd_import_vocal_midi)

    p = sub.add_parser("import-musicxml-into-project", aliases=["import-vocal-musicxml"])
    p.add_argument("project")
    p.add_argument("path")
    p.add_argument("--track", default="")
    p.add_argument("--start-ticks", type=int, default=0)
    p.add_argument("--lyric-verse", default="", help="optional MusicXML lyric verse number/name to make active; all verses remain preserved")
    p.set_defaults(func=cmd_import_musicxml_arrangement)


    p = sub.add_parser("import-score-files")
    p.add_argument("project")
    p.add_argument("paths", nargs="+")
    p.add_argument("--start-ticks", type=int, default=0)
    p.add_argument("--split-polyphony", action="store_true")
    p.set_defaults(func=cmd_import_score_files)

    p = sub.add_parser("import-musicxml")
    p.add_argument("path")
    p.add_argument("--title")
    p.add_argument("--mode", choices=["auto", "vocal", "midi"], default="auto")
    p.add_argument("--lyric-verse", default="", help="optional MusicXML lyric verse number/name to make active; all verses remain preserved")
    p.set_defaults(func=cmd_import_musicxml)

    p = sub.add_parser("import-vocal-ufdata")
    p.add_argument("project")
    p.add_argument("path")
    p.add_argument("--track", default="")
    p.add_argument("--start-ticks", type=int, default=0)
    p.set_defaults(func=cmd_import_vocal_ufdata)

    p = sub.add_parser("import-ufdata")
    p.add_argument("path")
    p.add_argument("--title")
    p.set_defaults(func=cmd_import_ufdata)

    p = sub.add_parser("import-svp")
    p.add_argument("path")
    p.add_argument("--title")
    p.set_defaults(func=cmd_import_svp)

    p = sub.add_parser("handoff", help="configure and use the external DAW handoff directory")
    handoff_sub = p.add_subparsers(dest="handoff_action", required=True)
    hp = handoff_sub.add_parser("status")
    hp.set_defaults(func=cmd_handoff)
    hp = handoff_sub.add_parser("configure")
    hp.add_argument("--path", default=None)
    hp.add_argument("--enable", action=argparse.BooleanOptionalAction, default=None)
    hp.add_argument("--watch", dest="watch_enabled", action=argparse.BooleanOptionalAction, default=None)
    hp.add_argument("--auto-mirror-renders", action=argparse.BooleanOptionalAction, default=None)
    hp.add_argument("--auto-mirror-exports", action=argparse.BooleanOptionalAction, default=None)
    hp.set_defaults(func=cmd_handoff)
    hp = handoff_sub.add_parser("scan")
    hp.set_defaults(func=cmd_handoff)
    hp = handoff_sub.add_parser("package")
    hp.add_argument("project")
    hp.set_defaults(func=cmd_handoff)
    hp = handoff_sub.add_parser("stems")
    hp.add_argument("project")
    hp.set_defaults(func=cmd_handoff)
    hp = handoff_sub.add_parser("rendered-vocal")
    hp.add_argument("project")
    hp.add_argument("track")
    hp.set_defaults(func=cmd_handoff)
    hp = handoff_sub.add_parser("clip")
    hp.add_argument("project")
    hp.add_argument("track")
    hp.add_argument("kind", choices=["audio", "midi", "vocal", "video"])
    hp.add_argument("clip")
    hp.set_defaults(func=cmd_handoff)

    p = sub.add_parser("export", allow_abbrev=False)
    p.add_argument("project")
    p.add_argument("format", choices=["abc", "mid", "lrc", "ustx", "ufdata", "svp", "vpr", "wav", "stems", "mp3", "flac", "ogg", "mp4", "video"])
    p.add_argument("output")
    p.add_argument("--start-ticks", type=int, default=None, help="optional export range start in project ticks for audio masters/stems/Export Video/MIDI/UFDATA")
    p.add_argument("--end-ticks", type=int, default=None, help="optional export range end in project ticks for audio masters/stems/Export Video/MIDI/UFDATA")
    p.add_argument("--video-range-mode", choices=["whole", "loop", "video"], default="video")
    p.add_argument("--video-file-type", choices=["mp4", "mov", "webm"], default="mp4")
    p.add_argument("--video-codec", default="h264")
    p.add_argument("--video-audio-codec", default="aac")
    p.add_argument("--video-width", type=int, default=None)
    p.add_argument("--video-height", type=int, default=None)
    p.add_argument("--video-frame-rate", type=float, default=None)
    p.add_argument("--video-bitrate", default="8M")
    p.add_argument("--video-audio-bitrate", default="320k")
    p.add_argument("--use-source-codecs", action="store_true")
    p.add_argument("--track-ids", default=None, help="optional comma-separated track ids for MIDI/UFDATA score-range export")
    p.add_argument("--ufdata-exclude-lyrics", action="store_true")
    p.add_argument("--ufdata-exclude-phonemes", action="store_true")
    p.add_argument("--ufdata-merge-tracks", action="store_true")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("export-abc", help="export a project's vocal/chord score as ABC notation for ACE Music Flash")
    p.add_argument("project")
    p.add_argument("output")
    p.add_argument("--track", default="")
    p.add_argument("--no-chords", action="store_true")
    p.add_argument("--include-ins", action="store_true")
    p.set_defaults(func=cmd_export_abc)

    p = sub.add_parser("flash", help="control or generate with local ACE Music v1 Flash HTTP daemon")
    flash_sub = p.add_subparsers(dest="flash_action", required=True)
    fp = flash_sub.add_parser("status")
    fp.set_defaults(func=cmd_flash)
    fp = flash_sub.add_parser("wake")
    fp.set_defaults(func=cmd_flash)
    fp = flash_sub.add_parser("generate")
    fp.add_argument("project")
    fp.add_argument("--caption", required=True)
    fp.add_argument("--mode", choices=["score", "prompt"], default="score")
    fp.add_argument("--track", default="")
    fp.add_argument("--lyrics", default=None)
    fp.add_argument("--duration", type=float, default=None)
    fp.add_argument("--seed", type=int, default=None)
    fp.add_argument("--no-chords", action="store_true")
    fp.add_argument("--include-ins", action="store_true")
    fp.add_argument("--output", default="")
    fp.add_argument("--import", dest="import_to_project", action="store_true")
    fp.add_argument("--track-name", default="")
    fp.add_argument("--split-stems", action="store_true")
    fp.add_argument("--extract-vocal-midi", action="store_true")
    fp.set_defaults(func=cmd_flash)

    p = sub.add_parser("system-diagnostics", help="inspect host GPU, memory, FFmpeg, and model readiness")
    p.set_defaults(func=cmd_system_diagnostics)

    p = sub.add_parser("diffsinger", help="manage OpenUtau DiffSinger ONNX voicebanks, vocoders, and AI pitch prediction")
    ds_sub = p.add_subparsers(dest="diffsinger_action", required=True)
    dp = ds_sub.add_parser("list")
    dp.set_defaults(func=cmd_diffsinger)
    dp = ds_sub.add_parser("catalog")
    dp.set_defaults(func=cmd_diffsinger)
    dp = ds_sub.add_parser("install")
    dp.add_argument("item_id")
    dp.add_argument("--use-mirror", action="store_true")
    dp.set_defaults(func=cmd_diffsinger)
    dp = ds_sub.add_parser("import")
    dp.add_argument("path")
    dp.add_argument("--kind", choices=["auto", "voicebank", "vocoder"], default="auto")
    dp.set_defaults(func=cmd_diffsinger)
    dp = ds_sub.add_parser("predict-pitch")
    dp.add_argument("project")
    dp.add_argument("track")
    dp.add_argument("--voicebank-id", default="")
    dp.add_argument("--steps", type=int, default=12)
    dp.add_argument("--start-ticks", type=int, default=None)
    dp.add_argument("--end-ticks", type=int, default=None)
    dp.set_defaults(func=cmd_diffsinger)
    dp = ds_sub.add_parser("bake-pitch")
    dp.add_argument("project")
    dp.add_argument("track")
    dp.add_argument("--voicebank-id", default="")
    dp.add_argument("--steps", type=int, default=12)
    dp.add_argument("--start-ticks", type=int, default=None)
    dp.add_argument("--end-ticks", type=int, default=None)
    dp.add_argument("--recalculate", action="store_true")
    dp.set_defaults(func=cmd_diffsinger)
    dp = ds_sub.add_parser("apply-phonemes")
    dp.add_argument("project")
    dp.add_argument("track")
    dp.add_argument("--voicebank-id", default="")
    dp.add_argument("--steps", type=int, default=12)
    dp.set_defaults(func=cmd_diffsinger)
    dp = ds_sub.add_parser("voice-mix")
    dp.add_argument("project")
    dp.add_argument("track")
    dp.add_argument("--mix-json", required=True)
    dp.set_defaults(func=cmd_diffsinger)

    sf_p = sub.add_parser("soundfont", help="manage lightweight open GM SoundFonts (.sf2) for MIDI/chord playback")
    sf_sub = sf_p.add_subparsers(dest="soundfont_action", required=True)
    sp = sf_sub.add_parser("list")
    sp.set_defaults(func=cmd_soundfont)
    sp = sf_sub.add_parser("install")
    sp.add_argument("item_id")
    sp.set_defaults(func=cmd_soundfont)

    return parser


_ASYNC_SERVICE_CLI_FUNCS = {
    cmd_ai_instrument,
    cmd_render_vocal,
    cmd_vocal2bgm,
    cmd_instrument_layer,
    cmd_add_layer_candidates,
    cmd_extract_stem,
    cmd_cover,
    cmd_text2music,
    cmd_sound_generate,
    cmd_speech_generate,
    cmd_video_compose,
    cmd_music_enhance,
    cmd_repaint,
    cmd_separate,
    cmd_svc,
    cmd_flash,
}


_READ_ONLY_PROJECT_CLI_FUNCS = {
    cmd_get_project,
    cmd_get_rendered_f0,
    cmd_get_speech_storyboard,
    cmd_get_video_composer,
    cmd_list_render_jobs,
    cmd_export,
    cmd_export_abc,
}


def _cli_command_requires_project_lock(args: argparse.Namespace) -> bool:
    func = getattr(args, "func", None)
    if func in _ASYNC_SERVICE_CLI_FUNCS or func in _READ_ONLY_PROJECT_CLI_FUNCS:
        return False
    if func is cmd_diffsinger and getattr(args, "diffsinger_action", None) == "predict-pitch":
        return False
    return True


_DEFAULT_BUILD_PARSER = build_parser


def main(argv: list[str] | None = None) -> None:
    configure_utf8_stdio()
    from bdf_studio.cli_gateway import maybe_run_grouped_cli

    if maybe_run_grouped_cli(argv, data_dir=DATA, handle_empty=(build_parser is _DEFAULT_BUILD_PARSER)):
        return
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        project_id = getattr(args, "project", None) or getattr(args, "project_id", None)
        if isinstance(project_id, str) and project_id and _cli_command_requires_project_lock(args):
            with project_mutation_lock(ProjectStore(DATA / "projects"), project_id):
                args.func(args)
        else:
            args.func(args)
    except Exception as exc:
        emit({"error": str(exc), "type": type(exc).__name__})
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()

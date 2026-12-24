"""Shared voice-library operations for API, CLI, and MCP surfaces."""
from __future__ import annotations

from collections.abc import Callable

from bdf_studio.core.models import Project
from bdf_studio.core.project_locks import project_mutation_lock
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.voice_library import VoiceLibrary, VoiceProfile


def scan_voice_usage(store: ProjectStore, voice: VoiceProfile) -> list[tuple[Project, object]]:
    """Find project tracks that reference a voice by id or by its audio path."""
    usages: list[tuple[Project, object]] = []
    for path in sorted(store.root.glob("*.bdfproj")):
        try:
            project = Project.load(path)
        except Exception as exc:
            raise ValueError(
                f"cannot safely inspect project '{path.name}' for voice references because it is unreadable or corrupt"
            ) from exc
        for track in project.tracks:
            if (
                track.voice_id == voice.id
                or (voice.path and track.reference_voice_path == voice.path)
                or any(
                    uv.voice_id == voice.id or (voice.path and uv.reference_voice_path == voice.path)
                    for uv in track.unison_voices
                )
            ):
                usages.append((project, track))
    return usages


def delete_voice_with_project_cleanup(
    store: ProjectStore,
    voice_library: VoiceLibrary,
    voice_id: str,
    unassign: bool = False,
    publish_project: Callable[[Project], None] | None = None,
) -> dict:
    """Delete a voice, either rejecting active use or explicitly unassigning it.

    The voice metadata/audio are removed only after every affected project has been
    durably saved, so a failed unassignment cannot silently strand the library state.
    """
    voice = voice_library.get(voice_id)
    if voice_library.is_premade_voice(voice):
        raise ValueError("built-in open demo voices cannot be deleted; assign a different voice or create a trimmed custom copy")
    usages = scan_voice_usage(store, voice)
    preset_usages = [
        preset
        for preset in voice_library.list_unison_presets()
        if any(
            uv.voice_id == voice.id or (voice.path and uv.reference_voice_path == voice.path)
            for uv in preset.voices
        )
    ]
    if (usages or preset_usages) and not unassign:
        if usages:
            project, track = usages[0]
            raise RuntimeError(f"voice is in use by project '{project.title}' track '{track.name}'")
        raise RuntimeError(f"voice is in use by vocal unison preset '{preset_usages[0].name}'")
    if usages:
        affected_ids = list(dict.fromkeys(project.id for project, _ in usages))
        published_projects: list[Project] = []
        for project_id in affected_ids:
            with project_mutation_lock(store, project_id):
                project = store.get(project_id)
                changed = False
                for track in project.tracks:
                    if track.voice_id == voice.id:
                        track.voice_id = ""
                        changed = True
                    if voice.path and track.reference_voice_path == voice.path:
                        track.reference_voice_path = None
                        changed = True
                    if track.unison_voices:
                        remaining_unison = []
                        unison_changed = False
                        for uv in track.unison_voices:
                            if uv.voice_id == voice.id:
                                unison_changed = True
                                continue
                            if voice.path and uv.reference_voice_path == voice.path:
                                uv.reference_voice_path = None
                                unison_changed = True
                            remaining_unison.append(uv)
                        if unison_changed:
                            track.unison_voices = remaining_unison
                            if not track.unison_voices and track.unison_enabled:
                                track.unison_enabled = False
                                track.unison_offset_ms = 12.0
                                track.unison_spread = 0.5
                            changed = True
                if changed:
                    store.save(project)
                    published_projects.append(project)
        if publish_project:
            for project in published_projects:
                publish_project(project)
    if preset_usages:
        presets_cleaned = 0
        for preset in preset_usages:
            remaining_voices = [
                uv
                for uv in preset.voices
                if uv.voice_id != voice.id and not (voice.path and uv.reference_voice_path == voice.path)
            ]
            if not remaining_voices:
                voice_library.delete_unison_preset(preset.id)
            else:
                all_presets = voice_library._load_unison_presets()
                for idx, item in enumerate(all_presets):
                    if item.id == preset.id:
                        all_presets[idx] = item.model_copy(update={"voices": remaining_voices})
                        break
                voice_library._save_unison_presets(all_presets)
            presets_cleaned += 1
    else:
        presets_cleaned = 0
    deleted = voice_library.delete(voice_id)
    return {"deleted": deleted.model_dump(mode="json"), "unassigned": len(usages), "presets_cleaned": presets_cleaned}

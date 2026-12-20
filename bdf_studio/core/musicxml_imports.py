"""Atomic arrangement placement of score-partwise MusicXML content."""
from __future__ import annotations

from typing import Any

from bdf_studio.core.editing import validate_project
from bdf_studio.core.midi_clips import place_imported_midi_project
from bdf_studio.core.models import Project, TrackType
from bdf_studio.core.vocal_imports import place_imported_vocal_midi_project

_MIDI_TARGET_TYPES = {TrackType.MIDI, TrackType.AI_INSTRUMENT}


def place_imported_musicxml_project(
    project: Project,
    imported: Project,
    target_track_id: str | None = None,
    start_ticks: int = 0,
) -> dict[str, Any]:
    """Atomically place vocal and instrumental MusicXML parts into a project.

    File tick zero maps to ``start_ticks`` and destination tempo remains authoritative.
    Vocal parts use durable vocal clips; instrumental parts use General MIDI clips.
    Because ACE does not document exact cross-type track ordering, BDF Studio uses a
    deterministic bounded interpretation: vocal targets receive the first vocal part,
    MIDI/AI-instrument targets receive instrumental clips for instrumental-only files,
    and otherwise new tracks are appended with vocal parts before instrumental parts.
    Mixed scores dropped on MIDI-capable targets fail loudly rather than inventing an
    undocumented cross-type ownership rule. ``instrumental_parts_imported`` counts
    source score parts containing instrumental notes; ``instrumental_tracks_imported``
    counts touched destination tracks, which can be lower when clips merge onto one
    target lane.
    """
    source_vocal = [track for track in imported.tracks if track.notes]
    source_instrumental = [track for track in imported.tracks if any(clip.notes for clip in track.midi_clips)]
    if not source_vocal and not source_instrumental:
        raise ValueError("MusicXML file contains no placeable vocal or instrumental notes")

    target = project.track(target_track_id) if target_track_id else None
    if target is not None:
        if target.type == TrackType.VOCAL:
            if not source_vocal:
                raise ValueError("instrumental MusicXML drag import requires a MIDI/AI-instrument track or empty arrangement canvas")
        elif target.type in _MIDI_TARGET_TYPES:
            if source_vocal and source_instrumental:
                raise ValueError("mixed vocal+instrumental MusicXML drag import onto a MIDI/AI-instrument target is not implemented yet; drop on a vocal track or empty canvas")
            if source_vocal:
                raise ValueError("vocal MusicXML drag import requires a vocal track or empty arrangement canvas")
        else:
            raise ValueError("MusicXML drag import requires a vocal, MIDI, or AI-instrument track, or an empty arrangement canvas")

    working = project.model_copy(deep=True)
    vocal_result: dict[str, Any] | None = None
    midi_result: dict[str, Any] | None = None
    if source_vocal:
        vocal_target = target_track_id if target is not None and target.type == TrackType.VOCAL else None
        vocal_result = place_imported_vocal_midi_project(
            working,
            imported,
            vocal_target,
            start_ticks,
            source_format="MusicXML",
        )
    if source_instrumental:
        midi_target = target_track_id if target is not None and target.type in _MIDI_TARGET_TYPES else None
        midi_result = place_imported_midi_project(working, imported, midi_target, start_ticks)

    validate_project(working)
    project.tracks = working.tracks
    project.updated_at = working.updated_at
    validate_project(project)

    touched_ids: list[str] = []
    for result in (vocal_result, midi_result):
        if not result:
            continue
        for track in result["tracks"]:
            if track.id not in touched_ids:
                touched_ids.append(track.id)
    touched = [project.track(track_id) for track_id in touched_ids]
    track_results = list((vocal_result or {}).get("track_results") or [])
    clips = list((midi_result or {}).get("clips") or [])
    return {
        "tracks": touched,
        "track_results": track_results,
        "clips": clips,
        "vocal_tracks_imported": int((vocal_result or {}).get("vocal_tracks_imported") or 0),
        "vocal_notes_imported": int((vocal_result or {}).get("vocal_notes_imported") or 0),
        "instrumental_parts_imported": len(source_instrumental),
        "instrumental_tracks_imported": len((midi_result or {}).get("tracks") or []),
        "instrumental_clips_imported": len(clips),
        "ppq_scaled": bool((vocal_result or {}).get("ppq_scaled") or (midi_result or {}).get("ppq_scaled")),
        "tempo_map_imported": False,
    }

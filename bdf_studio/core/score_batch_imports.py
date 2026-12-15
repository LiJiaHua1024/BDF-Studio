"""Atomic multi-file arrangement placement for supported score formats."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import Project
from bdf_studio.core.musicxml_imports import place_imported_musicxml_project
from bdf_studio.core.vocal_imports import place_imported_vocal_midi_project


def place_imported_score_file_batch(
    project: Project,
    items: Iterable[tuple[str, Project]],
    target_track_id: str | None = None,
    start_ticks: int = 0,
) -> dict[str, Any]:
    """Atomically place multiple pre-parsed score files onto empty canvas.

    This is a bounded interpretation of ACE's documented multi-file import. Files are
    placed in drop order as independent groups at the same file-zero tick. Because ACE
    does not document exact lane reuse/insertion when several files are dropped on an
    occupied lane, this slice requires an empty-canvas drop for multi-file batches.
    """
    parsed = list(items)
    if len(parsed) < 2:
        raise ValueError("multi-file score import requires at least two score files")
    if target_track_id:
        raise ValueError("multi-file score drag import currently requires an empty arrangement canvas; drop files individually onto an existing track")
    start_ticks = int(start_ticks)
    if start_ticks < 0:
        raise ValueError("multi-file score import start must be non-negative")

    working = project.model_copy(deep=True)
    file_results: list[dict[str, Any]] = []
    totals = {
        "vocal_tracks_imported": 0,
        "vocal_notes_imported": 0,
        "instrumental_parts_imported": 0,
        "instrumental_tracks_imported": 0,
        "instrumental_clips_imported": 0,
    }
    ppq_scaled = False
    for index, (source_format, imported) in enumerate(parsed):
        if source_format == "musicxml":
            result = place_imported_musicxml_project(working, imported, None, start_ticks)
        elif source_format in {"midi", "ufdata"}:
            result = place_imported_vocal_midi_project(
                working,
                imported,
                None,
                start_ticks,
                source_format="Ufdata" if source_format == "ufdata" else "MIDI",
            )
        else:
            raise ValueError(f"unsupported score import format: {source_format}")
        track_ids = [track.id for track in result["tracks"]]
        file_results.append({
            "index": index,
            "format": source_format,
            "track_ids": track_ids,
            "track_names": [track.name for track in result["tracks"]],
            "vocal_tracks_imported": int(result.get("vocal_tracks_imported") or 0),
            "vocal_notes_imported": int(result.get("vocal_notes_imported") or 0),
            "instrumental_parts_imported": int(result.get("instrumental_parts_imported") or 0),
            "instrumental_tracks_imported": int(result.get("instrumental_tracks_imported") or 0),
            "instrumental_clips_imported": int(result.get("instrumental_clips_imported") or 0),
        })
        for key in totals:
            totals[key] += int(result.get(key) or 0)
        ppq_scaled = ppq_scaled or bool(result.get("ppq_scaled"))

    validate_project(working)
    project.tracks = working.tracks
    project.updated_at = working.updated_at
    validate_project(project)

    touched_ids: list[str] = []
    for file_result in file_results:
        for track_id in file_result["track_ids"]:
            if track_id not in touched_ids:
                touched_ids.append(track_id)
    return {
        "tracks": [project.track(track_id) for track_id in touched_ids],
        "file_results": file_results,
        "files_imported": len(parsed),
        **totals,
        "ppq_scaled": ppq_scaled,
        "tempo_map_imported": False,
    }

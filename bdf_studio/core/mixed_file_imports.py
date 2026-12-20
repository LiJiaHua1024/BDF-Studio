"""Atomic mixed score/audio arrangement batch placement."""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from bdf_studio.core.audio_file_imports import place_imported_audio_file_batch
from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import Project
from bdf_studio.core.musicxml_imports import place_imported_musicxml_project
from bdf_studio.core.vocal_imports import place_imported_vocal_midi_project

MixedImportItem = tuple[str, Any, str]


def place_imported_mixed_file_batch(
    project: Project,
    items: Iterable[MixedImportItem],
    start_ticks: int = 0,
) -> dict[str, Any]:
    """Atomically place a mixed score/audio batch onto empty arrangement canvas.

    This is an explicit BDF Studio interpretation of ACE's documented multi-file import:
    files are materialized independently in original drop order with file tick zero at
    ``start_ticks``. Exact occupied-lane sequential reuse/insertion is undocumented, so
    this batch API has no target-lane mode.
    """
    parsed = list(items)
    if len(parsed) < 2:
        raise ValueError("mixed arrangement import requires at least two files")
    kinds = {kind for kind, _payload, _label in parsed}
    if kinds != {"audio", "score"}:
        raise ValueError("mixed arrangement import requires at least one supported score file and one supported audio file")
    start_ticks = int(start_ticks)
    if start_ticks < 0:
        raise ValueError("mixed arrangement import start must be non-negative")

    working = project.model_copy(deep=True)
    file_results: list[dict[str, Any]] = []
    totals = {
        "vocal_tracks_imported": 0,
        "vocal_notes_imported": 0,
        "instrumental_parts_imported": 0,
        "instrumental_tracks_imported": 0,
        "instrumental_clips_imported": 0,
        "audio_files_imported": 0,
    }
    ppq_scaled = False
    touched_ids: list[str] = []

    for index, (kind, payload, label) in enumerate(parsed):
        if kind == "score":
            source_format, imported = payload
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
                "kind": "score",
                "format": source_format,
                "name": label,
                "track_ids": track_ids,
                "track_names": [track.name for track in result["tracks"]],
                "vocal_tracks_imported": int(result.get("vocal_tracks_imported") or 0),
                "vocal_notes_imported": int(result.get("vocal_notes_imported") or 0),
                "instrumental_parts_imported": int(result.get("instrumental_parts_imported") or 0),
                "instrumental_tracks_imported": int(result.get("instrumental_tracks_imported") or 0),
                "instrumental_clips_imported": int(result.get("instrumental_clips_imported") or 0),
            })
            for key in ("vocal_tracks_imported", "vocal_notes_imported", "instrumental_parts_imported", "instrumental_tracks_imported", "instrumental_clips_imported"):
                totals[key] += int(result.get(key) or 0)
            ppq_scaled = ppq_scaled or bool(result.get("ppq_scaled"))
        elif kind == "audio":
            result = place_imported_audio_file_batch(working, [payload], None, start_ticks)
            audio_result = dict(result["file_results"][0])
            audio_result.update({"index": index, "kind": "audio", "format": Path(str(audio_result.get("name") or label)).suffix.lower().lstrip(".")})
            file_results.append(audio_result)
            track_ids = [str(audio_result["track_id"])]
            totals["audio_files_imported"] += 1
        else:
            raise ValueError(f"unsupported mixed arrangement import kind: {kind}")
        for track_id in track_ids:
            if track_id not in touched_ids:
                touched_ids.append(track_id)

    validate_project(working)
    project.tracks = working.tracks
    project.updated_at = working.updated_at
    validate_project(project)
    clip_ids = {str(item.get("clip_id")) for item in file_results if item.get("kind") == "audio" and item.get("clip_id")}
    durable_audio_clips = [clip for track in project.tracks for clip in track.clips if clip.id in clip_ids]
    return {
        "tracks": [project.track(track_id) for track_id in touched_ids],
        "clips": durable_audio_clips,
        "file_results": file_results,
        "files_imported": len(parsed),
        **totals,
        "ppq_scaled": ppq_scaled,
        "tempo_map_imported": False,
    }

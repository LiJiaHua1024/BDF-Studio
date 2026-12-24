from __future__ import annotations

import json
from pathlib import Path

from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.platform_utils import atomic_write_text
from bdf_studio.core.timing import stepped_tempo_events

UF_TICKS_PER_QUARTER = 480


def _uf_ticks(project: Project, ticks: int | float) -> int:
    return int(round(float(ticks) * UF_TICKS_PER_QUARTER / project.ppq))


def _phoneme_text(note) -> str:
    return " ".join(phoneme.symbol for phoneme in note.phonemes if phoneme.symbol)


def _reference_pitch_at_tick(notes, tick: float) -> float:
    if not notes:
        return 60.0
    for note in notes:
        if note.start_ticks <= tick <= note.end_ticks:
            return float(note.pitch)
    nearest = min(notes, key=lambda n: min(abs(tick - n.start_ticks), abs(tick - n.end_ticks)))
    return float(nearest.pitch)


def _export_pitch(project: Project, track: Track):
    points = sorted(track.active_vocal_lane("pitch_cents", copy_points=False), key=lambda point: point.ticks)
    if not points or any(point.curve != "step" for point in points) or any(point.voiced is False for point in points):
        # Ufdata pitch is optional. Continuous linear BDF Studio automation and explicit
        # voiceless regions are intentionally omitted rather than falsely stepped.
        return None
    if any(point.absolute_pitch is not None for point in points):
        notes = track.active_vocal_notes()
        values: list[float | None] = []
        for point in points:
            if point.absolute_pitch is not None:
                values.append(float(point.absolute_pitch))
            elif point.value == 0:
                values.append(None)
            else:
                ref = _reference_pitch_at_tick(notes, float(point.ticks))
                values.append(max(0.0, min(127.0, round(ref + float(point.value) / 100.0, 6))))
        return {
            "ticks": [_uf_ticks(project, point.ticks) for point in points],
            "values": values,
            "isAbsolute": True,
        }
    return {
        "ticks": [_uf_ticks(project, point.ticks) for point in points],
        "values": [round(float(point.value) / 100.0, 6) for point in points],
        "isAbsolute": False,
    }


def export_ufdata(project: Project, output_path: Path, include_lyrics: bool = True, include_phonemes: bool = True, merge_tracks: bool = False) -> Path:
    """Export vocal tracks as UtaFormatix `.ufdata` JSON.

    Ufdata carries vocal score data only. MIDI/AI-instrument/audio clips are therefore
    outside this format slice and are not silently misrepresented as sung notes.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    source_tracks = [track for track in project.tracks if track.type == TrackType.VOCAL]
    exported_tracks = []
    if merge_tracks and source_tracks:
        merged_notes = [note for track in source_tracks for note in track.active_vocal_notes()]
        source_tracks = [Track(name=project.title, notes=sorted(merged_notes, key=lambda note: (note.start_ticks, note.pitch)))]
    for track in source_tracks:
        notes = []
        for note in track.active_vocal_notes():
            phonemes = _phoneme_text(note)
            tick_on = _uf_ticks(project, note.start_ticks)
            tick_off = max(tick_on + 1, _uf_ticks(project, note.end_ticks))
            notes.append({
                "key": int(note.pitch),
                "tickOn": tick_on,
                "tickOff": tick_off,
                "lyric": note.lyric if include_lyrics else "",
                "phoneme": phonemes if include_phonemes and phonemes else None,
            })
        item = {"name": track.name, "notes": notes}
        pitch = None if merge_tracks else _export_pitch(project, track)
        if pitch is not None:
            item["pitch"] = pitch
        exported_tracks.append(item)
    signatures = project.normalized_signature_map()
    raw_prefix = (project.metadata or {}).get("ufdata_import", {}).get("measurePrefix", 0)
    measure_prefix = int(0 if raw_prefix is None else raw_prefix)
    if measure_prefix < 0:
        raise ValueError("invalid Ufdata measurePrefix: cannot be negative")
    payload = {
        "formatVersion": 1,
        "project": {
            "name": project.title,
            "tracks": exported_tracks,
            "timeSignatures": [
                {"measurePosition": point.bar, "numerator": point.numerator, "denominator": point.denominator}
                for point in signatures
            ],
            "tempos": [
                {"tickPosition": max(0, _uf_ticks(project, tick)), "bpm": round(float(bpm), 6)}
                for tick, bpm in stepped_tempo_events(project)
            ],
            "measurePrefix": measure_prefix,
        },
    }
    atomic_write_text(output_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output_path

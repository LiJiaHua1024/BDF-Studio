from __future__ import annotations

import json
import math
import os
import tempfile
import zipfile
from pathlib import Path

from bdf_studio.core.models import Project, TrackType
from bdf_studio.core.platform_utils import atomic_replace
from bdf_studio.core.timing import stepped_tempo_events

TICKS_PER_QUARTER_VPR = 480
FALLBACK_COMP_ID = "BEKDC85ZLWXHZECF"


def _vpr_ticks(project: Project, ticks: int) -> int:
    return int(round(ticks * TICKS_PER_QUARTER_VPR / project.ppq))


def _clamp_int(value: float, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, int(round(value))))


def _mixer_envelope(value: int) -> dict:
    return {
        "isFolded": True,
        "height": 40.0,
        "events": [{"pos": 0, "value": value}],
    }


def _volume_value(track_volume: float) -> int:
    vol = float(track_volume)
    if not math.isfinite(vol):
        raise ValueError("Track volume must be finite")
    if vol <= 0:
        return -898
    decibels = 20.0 * math.log10(vol)
    return _clamp_int(decibels * 10.0, -898, 60)


def _panpot_value(track_pan: float) -> int:
    pan = float(track_pan)
    if not math.isfinite(pan):
        raise ValueError("Track pan must be finite")
    return _clamp_int(pan * 64.0, -64, 64)


def export_vpr(project: Project, output_path: Path) -> Path:
    """Export a VOCALOID5-compatible VPR zip with Project/sequence.json.

    BDF Studio voice identities are not commercial VOCALOID compIDs. The score therefore
    uses the public schema-valid fallback voice identity rather than fabricating a
    singer mapping; users can choose the intended voicebank after host import.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tracks = []
    for track in project.tracks:
        if track.type != TrackType.VOCAL:
            continue
        notes = []
        for note in sorted(track.active_vocal_notes(), key=lambda item: (item.start_ticks, item.pitch, item.id)):
            notes.append(
                {
                    "duration": max(1, _vpr_ticks(project, note.duration_ticks)),
                    "exp": {"opening": 127},
                    "isProtected": False,
                    "lyric": note.lyric,
                    "number": _clamp_int(note.pitch, 0, 127),
                    "phoneme": "",
                    "pos": max(0, _vpr_ticks(project, note.start_ticks)),
                    "singingSkill": {
                        "duration": 158,
                        "weight": {"pre": 64, "post": 64},
                    },
                    "velocity": _clamp_int(note.velocity, 0, 127),
                    "vibrato": {"type": 0, "duration": 0},
                }
            )
        part_duration = max(1, _vpr_ticks(project, project.duration_ticks())) if notes else 1
        tracks.append(
            {
                "busNo": 0,
                "color": 0,
                "height": 0.0,
                "isFolded": False,
                "isMuted": bool(track.mute),
                "isSoloMode": bool(track.solo),
                "name": track.name,
                "panpot": _mixer_envelope(_panpot_value(track.pan)),
                "volume": _mixer_envelope(_volume_value(track.volume)),
                "parts": [
                    {
                        "controllers": [],
                        "duration": part_duration,
                        "name": track.name,
                        "notes": notes,
                        "pos": 0,
                        "styleName": "No Effect",
                        "voice": {"compID": FALLBACK_COMP_ID, "langID": 0},
                    }
                ],
                "type": 0,
            }
        )
    has_any_notes = any(track["parts"][0]["notes"] for track in tracks)
    project_end = max(1, _vpr_ticks(project, project.duration_ticks())) if has_any_notes else 1
    sequence = {
        "masterTrack": {
            "samplingRate": 44100,
            "loop": {"isEnabled": False, "begin": 0, "end": project_end},
            "tempo": {
                "isFolded": False,
                "height": 0.0,
                "global": {"isEnabled": False, "value": 12000},
                "events": [
                    {"pos": max(0, _vpr_ticks(project, ticks)), "value": _clamp_int(float(bpm) * 100.0, 2000, 30000)}
                    for ticks, bpm in stepped_tempo_events(project)
                ],
            },
            "timeSig": {
                "isFolded": False,
                "events": [
                    {
                        "bar": int(point.bar),
                        "numer": _clamp_int(point.numerator, 1, 255),
                        "denom": int(point.denominator) if int(point.denominator) in {1, 2, 4, 8, 16, 32} else 4,
                    }
                    for point in project.normalized_signature_map()
                ],
            },
            "volume": {
                "isFolded": False,
                "height": 0.0,
                "events": [{"pos": 0, "value": 0}],
            },
        },
        "title": project.title,
        "tracks": tracks,
        "vender": "Yamaha Corporation",
        "version": {"major": 5, "minor": 0, "revision": 0},
        "voices": [{"compID": FALLBACK_COMP_ID, "name": FALLBACK_COMP_ID}],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=output_path.parent, prefix=output_path.name + ".", suffix=".tmp")
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("Project/sequence.json", json.dumps(sequence, ensure_ascii=False, separators=(",", ":")))
        atomic_replace(temp_path, output_path)
    finally:
        temp_path.unlink(missing_ok=True)
    return output_path

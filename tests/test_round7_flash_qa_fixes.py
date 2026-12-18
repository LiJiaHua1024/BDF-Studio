from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import soundfile as sf
import yaml
from fastapi.testclient import TestClient

import bdf_studio.server.app as server_app
from bdf_studio.core.chords import (
    create_default_chord_clip,
    insert_chord_after,
    validate_chord_track,
)
from bdf_studio.core.enhance_replace import (
    apply_enhancement_replacement,
    snapshot_contributing_sources,
)
from bdf_studio.core.harmony import create_harmony_track
from bdf_studio.core.models import (
    AudioClip,
    FrozenTrackState,
    Note,
    Project,
    Track,
    TrackType,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.exporters.ustx import export_ustx


def _wav_bytes(seconds: float = 0.4, sr: int = 24000) -> bytes:
    buf = io.BytesIO()
    t = np.arange(int(seconds * sr)) / sr
    sf.write(buf, 0.1 * np.sin(2 * np.pi * 220 * t), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def test_enhance_replace_drops_empty_chord_clips_and_keeps_project_saveable(
    tmp_path: Path, monkeypatch
):
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    monkeypatch.setattr(server_app, "PROJECTS", projects_dir)
    store = ProjectStore(projects_dir)
    monkeypatch.setattr(server_app, "store", store)
    client = TestClient(server_app.app)

    project = store.create("Chord Replace Cleanup")
    vocal_track = next(t for t in project.tracks if t.type == TrackType.VOCAL)
    vocal_track.notes.append(
        Note(start_ticks=8000, duration_ticks=960, pitch=62, lyric="啊")
    )

    clip_full = create_default_chord_clip(project, 0)
    clip_end = clip_full.start_ticks + clip_full.duration_ticks
    clip_partial = create_default_chord_clip(project, clip_end + 480)
    store.save(project)

    # Selection covers every chord inside clip_full AND only the first beat of clip_partial.
    partial_cut_end = clip_partial.start_ticks + project.ppq
    snapshot = snapshot_contributing_sources(project, 0, partial_cut_end)
    result = apply_enhancement_replacement(project, snapshot)
    store.save(project)

    assert result["chord_events_cut"] >= 5
    remaining_ids = {clip.id for clip in project.chord_track.clips}
    assert clip_full.id not in remaining_ids
    assert clip_partial.id in remaining_ids
    assert all(clip.chords for clip in project.chord_track.clips)
    validate_chord_track(project)

    # Full project save, chord ops, and harmony creation must all continue to work.
    put_res = client.put(
        f"/api/projects/{project.id}",
        json=project.model_dump(mode="json"),
    )
    assert put_res.status_code == 200, put_res.text

    inserted = insert_chord_after(project, clip_partial.id)
    assert inserted.duration_ticks > 0
    new_clip = create_default_chord_clip(project, clip_partial.start_ticks + clip_partial.duration_ticks + 480)
    assert new_clip.chords
    harmony = create_harmony_track(project, vocal_track.id, mode="third_up")
    assert harmony.notes


def test_ustx_export_skips_disabled_and_frozen_cache_audio_clips(tmp_path: Path):
    active_wav = tmp_path / "active.wav"
    active_wav.write_bytes(_wav_bytes(0.5))

    project = Project(title="USTX Wave Filter")
    audio_track = Track(name="Backing", type=TrackType.AUDIO)
    audio_track.clips = [
        AudioClip(
            id="clip_active",
            path=str(active_wav),
            start_ticks=0,
            duration_ticks=480,
            label="ActiveTake",
        ),
        AudioClip(
            id="clip_disabled",
            path=str(tmp_path / "missing_disabled.wav"),
            start_ticks=960,
            duration_ticks=480,
            disabled=True,
            label="DisabledTake",
        ),
    ]

    vocal_track = Track(name="Lead", type=TrackType.VOCAL)
    vocal_track.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="ah"),
    ]
    frozen_cache_clip = AudioClip(
        id="clip_frozen_cache",
        path=str(tmp_path / "missing_freeze_cache.wav"),
        start_ticks=0,
        duration_ticks=480,
        label="FrozenCache",
    )
    vocal_track.clips = [frozen_cache_clip]
    vocal_track.frozen = FrozenTrackState(
        audio_path=frozen_cache_clip.path,
        audio_clip_id=frozen_cache_clip.id,
        duration_ticks=480,
        source_hash="src_test",
        context_hash="ctx_test",
    )
    project.tracks = [audio_track, vocal_track]

    out_path = tmp_path / "out.ustx"
    export_ustx(project, out_path)
    data = yaml.safe_load(out_path.read_text(encoding="utf-8"))

    wave_names = [part["name"] for part in data.get("wave_parts") or []]
    assert wave_names == ["ActiveTake"]
    assert len(data.get("voice_parts") or []) == 1
    assert len(data["voice_parts"][0]["notes"]) == 1

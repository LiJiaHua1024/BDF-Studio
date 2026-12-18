from __future__ import annotations

import json
import types
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
import yaml
from fastapi.testclient import TestClient

import bdf_studio.cli as cli
import bdf_studio.mcp_server as mcp_server
import bdf_studio.server.app as server_app
from bdf_studio.core.audio_editing import project_tempo_signature, set_clip_warp_enabled
from bdf_studio.core.editing import validate_project
from bdf_studio.core.media_library import projects_using_media, resolve_media
from bdf_studio.core.models import (
    AudioClip,
    Project,
    TempoPoint,
    Track,
    TrackType,
    VideoClip,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.templates import LocalTemplateLibrary
from bdf_studio.importers.svp import import_svp
from bdf_studio.importers.ustx import import_ustx


def _write_wav(path: Path, seconds: float = 2.0, sr: int = 24000) -> None:
    samples = int(round(seconds * sr))
    t = np.arange(samples, dtype=np.float32) / sr
    sf.write(path, 0.15 * np.sin(2 * np.pi * 220 * t), sr, format="WAV", subtype="PCM_16")


def test_media_library_and_api_reject_non_audio_files_and_track_video_references(
    tmp_path: Path, monkeypatch
):
    projects_dir = tmp_path / "projects"
    uploads_dir = tmp_path / "uploads"
    projects_dir.mkdir()
    uploads_dir.mkdir()
    monkeypatch.setattr(server_app, "PROJECTS", projects_dir)
    monkeypatch.setattr(server_app, "UPLOADS", uploads_dir)
    store = ProjectStore(projects_dir)
    monkeypatch.setattr(server_app, "store", store)
    client = TestClient(server_app.app)

    wav_path = uploads_dir / "upload_lead_take.wav"
    _write_wav(wav_path, seconds=0.5)
    video_path = uploads_dir / "video_demo.mp4"
    video_path.write_bytes(b"ftypmp42")
    meta_path = uploads_dir / "media_metadata.json"
    meta_path.write_text("{}", encoding="utf-8")
    collections_path = uploads_dir / "media_smart_collections.json"
    collections_path.write_text("[]", encoding="utf-8")

    assert resolve_media(uploads_dir, wav_path.name) == wav_path.resolve()
    for protected in (video_path.name, meta_path.name, collections_path.name):
        with pytest.raises(KeyError):
            resolve_media(uploads_dir, protected)
        response = client.delete(f"/api/media/{protected}")
        assert response.status_code == 404

    assert video_path.exists()
    assert meta_path.exists()
    assert collections_path.exists()

    project = store.create("Video Ref Check")
    project.video_track.visible = True
    project.video_track.clip = VideoClip(
        path=str(wav_path),
        start_ticks=0,
        duration_ticks=960,
    )
    store.save(project)

    assert projects_using_media(store, wav_path) == [project.id]


def test_import_svp_and_ustx_trim_overlapping_vocal_notes(tmp_path: Path):
    svp_path = tmp_path / "overlap.svp"
    svp_payload = {
        "version": 135,
        "time": {
            "meter": [{"index": 0, "numerator": 4, "denominator": 4}],
            "tempo": [{"position": 0, "bpm": 120.0}],
        },
        "library": [],
        "tracks": [
            {
                "name": "Lead",
                "mainRef": {"groupID": "grp-main", "blickOffset": 0, "isInstrumental": False},
                "mainGroup": {
                    "uuid": "grp-main",
                    "name": "Main",
                    "notes": [
                        {"onset": 0, "duration": 1470000000, "pitch": 60, "lyrics": "la"},
                        {"onset": 705600000, "duration": 1470000000, "pitch": 62, "lyrics": "ba"},
                        {"onset": 705600000, "duration": 735000000, "pitch": 64, "lyrics": "ca"},
                    ],
                    "parameters": {},
                },
                "groups": [],
                "mixer": {"gainDecibel": 0.0, "pan": 0.0, "mute": False, "solo": False},
            }
        ],
    }
    svp_path.write_text(json.dumps(svp_payload), encoding="utf-8")
    svp_project = import_svp(svp_path)
    svp_notes = svp_project.vocal_tracks()[0].notes
    assert len(svp_notes) == 2
    assert [(n.start_ticks, n.duration_ticks, n.pitch) for n in svp_notes] == [
        (0, 480, 60),
        (480, 500, 64),
    ]
    validate_project(svp_project)

    ustx_path = tmp_path / "overlap.ustx"
    ustx_payload = {
        "name": "Overlap USTX",
        "bpm": 120.0,
        "beat_per_bar": 4,
        "beat_unit": 4,
        "tracks": [{"track_name": "Lead"}],
        "voice_parts": [
            {
                "track_no": 0,
                "position": 0,
                "notes": [
                    {"position": 0, "duration": 960, "tone": 60, "lyric": "a"},
                    {"position": 480, "duration": 960, "tone": 62, "lyric": "i"},
                    {"position": 480, "duration": 480, "tone": 64, "lyric": "u"},
                ],
            }
        ],
    }
    ustx_path.write_text(yaml.safe_dump(ustx_payload, allow_unicode=True), encoding="utf-8")
    ustx_project = import_ustx(ustx_path)
    ustx_notes = ustx_project.vocal_tracks()[0].notes
    assert len(ustx_notes) == 2
    assert [(n.start_ticks, n.duration_ticks, n.pitch) for n in ustx_notes] == [
        (0, 480, 60),
        (480, 480, 64),
    ]
    validate_project(ustx_project)


def test_project_tempo_signature_includes_curve_mid_bpm():
    base = Project(
        title="Curve Sig",
        bpm=120.0,
        tempo_map=[
            TempoPoint(ticks=0, bpm=120.0, curve="step"),
            TempoPoint(ticks=960, bpm=140.0, curve="linear", curve_mid_bpm=124.0),
        ],
    )
    modified = Project(
        title="Curve Sig",
        bpm=120.0,
        tempo_map=[
            TempoPoint(ticks=0, bpm=120.0, curve="step"),
            TempoPoint(ticks=960, bpm=140.0, curve="linear", curve_mid_bpm=136.0),
        ],
    )
    assert project_tempo_signature(base) != project_tempo_signature(modified)


def test_identity_warp_activation_projects_beats_into_warp_target_seconds(tmp_path: Path):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    wav = uploads / "beat_clip.wav"
    _write_wav(wav, seconds=3.0)

    project = Project(title="Identity Warp Beats", bpm=120.0)
    clip = AudioClip(
        path=str(wav),
        start_ticks=0,
        offset_ticks=480,  # 0.5s into file at 120 BPM
        duration_ticks=960,  # 1.0s visible span (0.5s..1.5s)
        beat_times=[0.2, 0.5, 1.0, 1.5, 2.2],
        downbeat_times=[0.5, 1.5],
    )
    audio_track = Track(name="Backing", type=TrackType.AUDIO, clips=[clip])
    project.add_track(audio_track)

    updated, proxy = set_clip_warp_enabled(project, clip, True, uploads)
    assert proxy is None
    assert updated.warp_active is True
    assert updated.beat_times == [0.0, 0.5, 1.0]
    assert updated.downbeat_times == [0.0, 1.0]
    assert updated.warp_source is not None
    assert updated.warp_source["beat_times"] == [0.2, 0.5, 1.0, 1.5, 2.2]
    assert updated.warp_source["downbeat_times"] == [0.5, 1.5]

    restored, _ = set_clip_warp_enabled(project, updated, False, uploads)
    assert restored.warp_active is False
    assert restored.beat_times == [0.2, 0.5, 1.0, 1.5, 2.2]
    assert restored.downbeat_times == [0.5, 1.5]


def test_cli_and_mcp_duplicate_project_detach_template_instance_assets(
    tmp_path: Path, monkeypatch, capsys
):
    data_dir = tmp_path / "data"
    projects_dir = data_dir / "projects"
    uploads_dir = data_dir / "uploads"
    templates = LocalTemplateLibrary(data_dir / "templates", data_dir / "template_instances")
    projects_dir.mkdir(parents=True)
    uploads_dir.mkdir(parents=True)
    store = ProjectStore(projects_dir)

    monkeypatch.setattr(cli, "DATA", data_dir)
    monkeypatch.setattr(mcp_server, "store", store)
    monkeypatch.setattr(mcp_server, "template_library", templates)
    monkeypatch.setattr(mcp_server, "UPLOADS", uploads_dir)

    source = store.create("Template Source")
    source_asset_dir = templates.instances_root / source.id / "assets"
    source_asset_dir.mkdir(parents=True)
    source_wav = source_asset_dir / "backing.wav"
    _write_wav(source_wav, seconds=0.5)
    source.add_track(
        Track(
            name="InstBacking",
            type=TrackType.AUDIO,
            clips=[AudioClip(path=str(source_wav), start_ticks=0, duration_ticks=960)],
        )
    )
    store.save(source)

    cli.cmd_duplicate_project(types.SimpleNamespace(project=source.id, title="CLI Copy"))
    cli_payload = json.loads(capsys.readouterr().out)
    cli_dup = store.get(cli_payload["id"])
    cli_clip_path = Path(cli_dup.tracks[-1].clips[0].path).resolve()
    assert cli_clip_path != source_wav.resolve()
    assert cli_clip_path.is_relative_to((templates.instances_root / cli_dup.id).resolve())
    assert cli_clip_path.is_file()

    mcp_payload = json.loads(mcp_server.duplicate_project(source.id, title="MCP Copy"))
    mcp_dup = store.get(mcp_payload["id"])
    mcp_clip_path = Path(mcp_dup.tracks[-1].clips[0].path).resolve()
    assert mcp_clip_path != source_wav.resolve()
    assert mcp_clip_path.is_relative_to((templates.instances_root / mcp_dup.id).resolve())
    assert mcp_clip_path.is_file()

    templates.cleanup_instance_assets(source.id, store=store)
    assert cli_clip_path.is_file()
    assert mcp_clip_path.is_file()

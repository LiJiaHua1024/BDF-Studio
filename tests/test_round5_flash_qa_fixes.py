from __future__ import annotations

import io
import json
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
import yaml
from fastapi.testclient import TestClient

from bdf_studio import cli
from bdf_studio.core.diffsinger_library import DiffSingerMelSpec, DiffSingerVoicebank
from bdf_studio.core.freeze import freeze_source_hash
from bdf_studio.core.models import (
    AudioClip,
    FrozenTrackState,
    Note,
    Phoneme,
    Project,
    Track,
    TrackType,
)
from bdf_studio.core.phonemes import ensure_ordered_note_phonemes
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines.diffsinger_phonemes import (
    build_diffsinger_note_sequence,
    load_voicebank_phoneme_resources,
)
from bdf_studio.server import app as server_app
from bdf_studio.server.render_service import RenderService


class _DesktopManagerStub:
    def __init__(self, allowed_roots: list[Path] | None = None):
        self.security_token = "secret-token"
        self.allowed_roots = [str(p) for p in (allowed_roots or [])]


def _wav_bytes(seconds: float = 0.4, sr: int = 24000) -> bytes:
    buf = io.BytesIO()
    t = np.arange(int(seconds * sr)) / sr
    sf.write(buf, 0.1 * np.sin(2 * np.pi * 220 * t), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _setup_client(monkeypatch, tmp_path: Path) -> tuple[TestClient, ProjectStore, Path]:
    data = tmp_path / "data"
    projects_dir = data / "projects"
    renders_dir = data / "renders"
    uploads_dir = data / "uploads"
    exports_dir = data / "exports"
    for folder in (projects_dir, renders_dir, uploads_dir, exports_dir):
        folder.mkdir(parents=True, exist_ok=True)
    store = ProjectStore(projects_dir)
    service = RenderService(store, renders_dir)
    monkeypatch.setattr(server_app, "DATA", data)
    monkeypatch.setattr(server_app, "PROJECTS", projects_dir)
    monkeypatch.setattr(server_app, "RENDERS", renders_dir)
    monkeypatch.setattr(server_app, "UPLOADS", uploads_dir)
    monkeypatch.setattr(server_app, "EXPORTS", exports_dir)
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "render_service", service)
    monkeypatch.setattr(server_app, "_desktop_window_manager", _DesktopManagerStub([tmp_path]))
    return TestClient(server_app.app), store, uploads_dir


def _minimal_ustx_payload(wave_rel_path: str) -> dict:
    return {
        "name": "WaveTraversalTest",
        "bpm": 120.0,
        "beat_per_bar": 4,
        "beat_unit": 4,
        "tracks": [{"phonemizer": "OpenUtau.Core.DefaultPhonemizer", "renderer_settings": {"renderer": "CLASSIC"}}],
        "voice_parts": [{"name": "New Part", "track_no": 0, "position": 0, "notes": []}],
        "wave_parts": [
            {
                "name": "Backing",
                "track_no": 0,
                "position": 0,
                "skip": 0,
                "trim": 0,
                "fadein": 0,
                "fadeout": 0,
                "file_duration_ms": 400.0,
                "relative_path": wave_rel_path,
            }
        ],
    }


def test_ustx_http_and_zip_imports_block_wave_path_traversal(monkeypatch, tmp_path: Path):
    client, _store, uploads_dir = _setup_client(monkeypatch, tmp_path)
    outside_wav = tmp_path / "outside.wav"
    outside_wav.write_bytes(_wav_bytes(0.4))

    traversal_ustx = yaml.safe_dump(_minimal_ustx_payload("../outside.wav"), sort_keys=False)
    resp_raw = client.post(
        "/api/import/ustx",
        files={"file": ("traversal.ustx", traversal_ustx.encode("utf-8"), "application/x-yaml")},
    )
    assert resp_raw.status_code == 422

    drive_ustx = yaml.safe_dump(_minimal_ustx_payload("C:/Windows/Media/chord.wav"), sort_keys=False)
    resp_drive = client.post(
        "/api/import/ustx",
        files={"file": ("drive.ustx", drive_ustx.encode("utf-8"), "application/x-yaml")},
    )
    assert resp_drive.status_code == 422

    bad_zip_buf = io.BytesIO()
    with zipfile.ZipFile(bad_zip_buf, "w") as zf:
        zf.writestr("song.ustx", yaml.safe_dump(_minimal_ustx_payload("../../outside.wav"), sort_keys=False))
    resp_bad_zip = client.post(
        "/api/import/ustx",
        files={"file": ("bad_pkg.zip", bad_zip_buf.getvalue(), "application/zip")},
    )
    assert resp_bad_zip.status_code == 422
    pkg_dir = uploads_dir / "ustx_packages"
    assert not pkg_dir.exists() or list(pkg_dir.iterdir()) == []

    good_zip_buf = io.BytesIO()
    with zipfile.ZipFile(good_zip_buf, "w") as zf:
        zf.writestr("song.ustx", yaml.safe_dump(_minimal_ustx_payload("Audio/backing.wav"), sort_keys=False))
        zf.writestr("Audio/backing.wav", _wav_bytes(0.4))
    resp_good_zip = client.post(
        "/api/import/ustx",
        files={"file": ("good_pkg.zip", good_zip_buf.getvalue(), "application/zip")},
    )
    assert resp_good_zip.status_code == 200
    tracks = resp_good_zip.json()["tracks"]
    assert tracks[0]["clips"]


def test_desktop_import_accepts_bdfproj_and_openace_json(monkeypatch, tmp_path: Path):
    client, store, _uploads = _setup_client(monkeypatch, tmp_path)
    existing = Project(title="Existing Workspace Project", bpm=120)
    existing.add_track(Track(name="Lead", type=TrackType.VOCAL))
    store.save(existing)

    bdfproj_path = tmp_path / "demo_song.bdfproj"
    bdfproj_payload = existing.model_copy(deep=True)
    bdfproj_payload.title = "Imported From BDFProj"
    bdfproj_path.write_text(bdfproj_payload.model_dump_json(indent=2), encoding="utf-8")

    openace_path = tmp_path / "legacy_song.openace.json"
    openace_payload = Project(title="Legacy OpenACE Project", bpm=110)
    openace_payload.add_track(Track(name="Vocal", type=TrackType.VOCAL))
    openace_path.write_text(openace_payload.model_dump_json(indent=2), encoding="utf-8")

    headers = {"x-bdf-studio-desktop-token": "secret-token"}
    r1 = client.post("/api/desktop/import/project", json={"kind": "bdfproj", "path": str(bdfproj_path)}, headers=headers)
    assert r1.status_code == 200
    p1 = r1.json()
    assert p1["title"] == "Imported From BDFProj"
    assert p1["id"] != existing.id

    r2 = client.post("/api/desktop/import/project", json={"kind": "project", "path": str(openace_path)}, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["title"] == "Legacy OpenACE Project"


def test_frozen_audio_track_rejects_consolidate_process_warp_before_disk_write(monkeypatch, tmp_path: Path):
    client, store, uploads_dir = _setup_client(monkeypatch, tmp_path)
    wav_path = tmp_path / "stem.wav"
    wav_path.write_bytes(_wav_bytes(0.8))

    project = Project(title="Frozen Audio Lock", bpm=120)
    track = Track(name="Backing", type=TrackType.AUDIO)
    clip1 = AudioClip(path=str(wav_path), start_ticks=0, duration_ticks=480, label="Part 1")
    clip2 = AudioClip(path=str(wav_path), start_ticks=480, duration_ticks=480, label="Part 2")
    track.clips = [clip1, clip2]
    project.add_track(track)
    frozen_cache = uploads_dir / "freeze_cache.wav"
    frozen_cache.write_bytes(_wav_bytes(0.8))
    cache_clip = AudioClip(path=str(frozen_cache), start_ticks=0, duration_ticks=960, label="Frozen")
    track.clips.append(cache_clip)
    src_hash = freeze_source_hash(track)
    track.frozen = FrozenTrackState(
        source_hash=src_hash,
        context_hash="ctx-test",
        audio_clip_id=cache_clip.id,
        audio_path=str(frozen_cache),
        duration_ticks=960,
    )
    store.save(project)

    before_files = set(uploads_dir.iterdir())
    assert client.post(f"/api/projects/{project.id}/clips/consolidate", json={"clip_ids": [clip1.id, clip2.id]}).status_code == 422
    assert client.post(f"/api/projects/{project.id}/tracks/{track.id}/clips/consolidate", json={"clip_ids": [clip1.id, clip2.id]}).status_code == 422
    assert client.post(f"/api/projects/{project.id}/tracks/{track.id}/clips/{clip1.id}/process", json={"operation": "reverse"}).status_code == 422
    assert client.post(f"/api/projects/{project.id}/tracks/{track.id}/clips/{clip1.id}/warp", json={"enabled": False}).status_code == 422
    assert set(uploads_dir.iterdir()) == before_files

    track.frozen = None
    track.clips = [clip1]
    store.save(project)

    def boom_save(_proj):
        raise RuntimeError("simulated disk error")

    monkeypatch.setattr(store, "save", boom_save)
    with pytest.raises(RuntimeError):
        client.post(f"/api/projects/{project.id}/tracks/{track.id}/clips/{clip1.id}/process", json={"operation": "reverse"})
    assert set(uploads_dir.iterdir()) == before_files


def test_export_project_validation_errors_return_422(monkeypatch, tmp_path: Path):
    client, store, _uploads = _setup_client(monkeypatch, tmp_path)
    project = Project(title="Export Errors", bpm=120)
    project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    store.save(project)

    bad_track_ids = client.get(f"/api/projects/{project.id}/export/mid?start_ticks=0&end_ticks=960&track_ids=%20,%20")
    assert bad_track_ids.status_code == 422

    def raise_master_error(*_args, **_kwargs):
        raise RuntimeError("no audible master content")

    monkeypatch.setattr(server_app, "export_master_wav", raise_master_error)
    bad_master = client.get(f"/api/projects/{project.id}/export/wav")
    assert bad_master.status_code == 422


def test_cli_project_id_and_plugins_acquire_mutation_lock(monkeypatch, tmp_path: Path):
    locked_calls: list[str] = []

    @contextmanager
    def fake_lock(_store, project_id: str):
        locked_calls.append(project_id)
        yield

    monkeypatch.setattr(cli, "project_mutation_lock", fake_lock)
    monkeypatch.setattr(cli, "emit", lambda _payload: None)
    parser = cli.build_parser()
    fake_cmd = SimpleNamespace(func=lambda args: None)
    monkeypatch.setattr(parser, "parse_args", lambda _argv=None: SimpleNamespace(project_id="proj_via_id", func=fake_cmd.func))
    monkeypatch.setattr(cli, "build_parser", lambda: parser)
    cli.main([])
    assert locked_calls == ["proj_via_id"]

    monkeypatch.undo()
    monkeypatch.setattr(cli, "emit", lambda _payload: None)
    locked_plugins: list[str] = []
    inspect_while_locked: list[bool] = []
    is_locked = False

    @contextmanager
    def fake_plugin_lock(_store, project_id: str):
        nonlocal is_locked
        locked_plugins.append(project_id)
        is_locked = True
        try:
            yield
        finally:
            is_locked = False

    project = Project(id="proj_cli", title="Plugin CLI", bpm=120)
    track = project.add_track(Track(name="Vocal", type=TrackType.VOCAL))
    store = ProjectStore(tmp_path / "projects")
    store.save(project)

    monkeypatch.setattr(cli, "project_mutation_lock", fake_plugin_lock)
    monkeypatch.setattr(cli, "services", lambda: (store, None))
    monkeypatch.setattr(cli, "save_and_notify", lambda st, pr: st.save(pr))
    monkeypatch.setattr(
        "bdf_studio.engines.plugins.inspect_plugin_isolated",
        lambda path, plugin_name=None: (
            inspect_while_locked.append(is_locked),
            {"id": "ext1", "name": "DemoVST", "path": path, "format": "vst3", "parameters": []},
        )[1],
    )
    monkeypatch.setattr(
        "bdf_studio.core.editing.add_external_plugin_effect",
        lambda pr, desc, owner: SimpleNamespace(model_dump=lambda mode=None: {"id": "fx1"}),
    )

    plugin_args = SimpleNamespace(operation="add-effect", arguments=[project.id, str(tmp_path / "demo.vst3")], owner="track", owner_id=track.id, plugin_name="")
    cli.cmd_plugins(plugin_args)
    assert inspect_while_locked == [False]
    assert locked_plugins == [project.id]


def test_diffsinger_saved_auto_phonemes_and_melisma_continuation(tmp_path: Path):
    vb_root = tmp_path / "singer"
    vb_root.mkdir(parents=True, exist_ok=True)
    (vb_root / "dsdict.yaml").write_text(
        yaml.safe_dump(
            {
                "symbols": [
                    {"symbol": "n_ds", "type": "nasal"},
                    {"symbol": "i_ds", "type": "vowel"},
                    {"symbol": "s_ja", "type": "stop"},
                    {"symbol": "a_ja", "type": "vowel"},
                ],
                "entries": [
                    {"grapheme": "ni", "phonemes": ["n_ds", "i_ds"]},
                    {"grapheme": "sa", "phonemes": ["s_ja", "a_ja"]},
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (vb_root / "dsconfig.yaml").write_text(
        yaml.safe_dump(
            {
                "phonemes": "phonemes.json",
                "dictionaries": "dsdict.yaml",
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (vb_root / "phonemes.json").write_text(
        json.dumps({"SP": 0, "AP": 1, "n_ds": 2, "i_ds": 3, "s_ja": 4, "a_ja": 5}),
        encoding="utf-8",
    )
    vb = DiffSingerVoicebank(
        id="test_ds",
        name="TestDS",
        author="Test",
        root_dir=str(vb_root),
        config_dir=str(vb_root),
        config_path=str(vb_root / "dsconfig.yaml"),
        acoustic_path=str(vb_root / "acoustic.onnx"),
        phonemes_path=str(vb_root / "phonemes.json"),
        languages=["zh", "ja"],
        speakers=[],
        speaker_emb_paths=[],
        mel_spec=DiffSingerMelSpec(),
    )
    resources = load_voicebank_phoneme_resources(vb)

    project = Project(title="DS Melisma", bpm=120)
    track = project.add_track(Track(name="Vocal", type=TrackType.VOCAL, language="zh", engine="diffsinger"))
    n1 = Note(pitch=60, start_ticks=0, duration_ticks=480, lyric="你")
    n2 = Note(pitch=62, start_ticks=480, duration_ticks=480, lyric="-")
    n3 = Note(
        pitch=64,
        start_ticks=960,
        duration_ticks=480,
        lyric="你",
        phonemes=[
            Phoneme(symbol="n_ds", start_ms=-30.0, duration_ms=60.0, is_vowel=False, locked=True),
            Phoneme(symbol="a_ja", start_ms=0.0, duration_ms=440.0, is_vowel=True, locked=True),
        ],
    )
    track.notes = [n1, n2, n3]
    ensure_ordered_note_phonemes(
        track.notes,
        lambda _n: "zh",
        lambda n: project.tick_duration_seconds(n.start_ticks, n.duration_ticks) * 1000.0,
        require_beat_anchor=False,
    )
    assert n2.phonemes

    seq = build_diffsinger_note_sequence(track.notes, project, "zh", resources)
    assert seq[0].phonemes == ["n_ds", "i_ds"]
    assert seq[0].is_extension is False
    assert seq[1].phonemes == ["i_ds"]
    assert seq[1].is_extension is True
    assert seq[2].phonemes == ["n_ds", "a_ja"]


def test_tauri_lib_rs_process_group_and_lossy_log_streaming():
    lib_rs = (Path(__file__).resolve().parents[1] / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "cmd.process_group(0);" in lib_rs
    assert '"-TERM"' in lib_rs
    assert '"-KILL"' in lib_rs
    assert "fn stream_child_pipe" in lib_rs
    assert "read_until(b'\\n'" in lib_rs
    assert "String::from_utf8_lossy" in lib_rs

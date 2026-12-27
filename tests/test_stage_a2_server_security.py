"""Stage A2 regression tests for server NameError, security, logging, diagnostics, and downloader."""
from __future__ import annotations

import asyncio
import io
import logging
import sys
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

import bdf_studio.server.app as server_app
from bdf_studio.core.desktop_logging import configure_desktop_logging, read_log_tail
from bdf_studio.core.handoff import HandoffService, export_handoff_package
from bdf_studio.core.models import AudioClip, Note, Track, TrackType, VocalClip
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.runtime_diagnostics import (
    _collect_models_status,
    redact_runtime_diagnostics,
)
from bdf_studio.core.update_check import version_is_newer
from bdf_studio.core.voice_library import VoiceLibrary
from bdf_studio.core.voice_operations import delete_voice_with_project_cleanup
from bdf_studio.engines import downloader
from bdf_studio.server.bootstrap_manager import BootstrapInstallManager
from bdf_studio.server.events import EventBus


def _make_wav(path: Path, seconds: float = 0.5, sr: int = 48000) -> Path:
    t = np.arange(int(sr * seconds)) / float(sr)
    data = (0.2 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    sf.write(str(path), np.column_stack([data, data]), sr, subtype="PCM_24")
    return path


def test_put_mv_scene_and_export_wav_no_nameerror(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    exports = tmp_path / "exports"
    exports.mkdir()
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "EXPORTS", exports)
    wav = _make_wav(tmp_path / "bgm.wav")
    proj = store.create("Smoke Project")
    audio_t = proj.add_track(Track(name="BGM", type=TrackType.AUDIO))
    audio_t.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=480))
    proj.metadata["mv"] = {"archetype": "vinyl", "aspect": "1:1", "colors": ["#112233"]}
    store.save(proj)

    client = TestClient(server_app.app)
    ok_put = client.put(f"/api/projects/{proj.id}", json=store.get(proj.id).model_dump(mode="json"))
    assert ok_put.status_code == 200, ok_put.text

    for bad_scene in ({"archetype": "karaoke"}, {"colors": ["red"]}, {"bogus": 1}):
        bad_payload = store.get(proj.id).model_dump(mode="json")
        bad_payload["metadata"]["mv"] = bad_scene
        bad_put = client.put(f"/api/projects/{proj.id}", json=bad_payload)
        assert bad_put.status_code == 422, bad_scene
    assert store.get(proj.id).metadata["mv"]["archetype"] == "vinyl"

    # The retired karaoke_style key is no longer validated on PUT.
    legacy_payload = store.get(proj.id).model_dump(mode="json")
    legacy_payload["metadata"]["karaoke_style"] = {"font_size": 999}
    assert client.put(f"/api/projects/{proj.id}", json=legacy_payload).status_code == 200

    retired = client.post(f"/api/projects/{proj.id}/export/lyrics-cover-frame", json={"karaoke_style": {}})
    assert retired.status_code in (404, 405)

    wav_resp = client.get(f"/api/projects/{proj.id}/export/wav")
    assert wav_resp.status_code == 200, wav_resp.text
    assert wav_resp.content[:4] == b"RIFF"


def test_safe_bg_catalog_logs_and_emits_sanitized_event(monkeypatch):
    published: list[tuple[str, dict]] = []
    monkeypatch.setattr(server_app.event_bus, "publish", lambda et, pl: published.append((et, pl)))
    server_app._safe_bg_catalog(
        lambda: (_ for _ in ()).throw(RuntimeError(r"failed at C:\Users\Alice\secret.bin ?token=SECRET999"))
    )
    assert len(published) == 1
    assert published[0][0] == "catalog_install_error"
    err = published[0][1]["error"]
    assert "SECRET999" not in err
    assert "Alice" not in err


def test_json_body_limit_and_remote_host_origin_anti_reflection(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    client = TestClient(server_app.app)

    huge_json = '{"title":"' + ("A" * (11 * 1024 * 1024)) + '"}'
    oversized = client.post(
        "/api/projects",
        content=huge_json,
        headers={"Content-Type": "application/json"},
    )
    assert oversized.status_code == 413

    # Unknown /api subpaths return 404 even for POST/PUT/DELETE instead of StaticFiles 405
    assert client.post("/api/projects/nonexistent_id/definitely_unknown_subpath").status_code == 404

    server_app.set_runtime_security(api_token="tok-123", remote_mode=True)
    try:
        evil = client.get(
            "/api/projects",
            headers={
                "Host": "evil.example.com",
                "Origin": "https://evil.example.com",
                "X-BDF-Studio-Token": "tok-123",
            },
        )
        assert evil.status_code == 403
    finally:
        server_app.set_runtime_security(api_token=None, remote_mode=None)


def test_note_request_strict_int_and_track_type_guard(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    proj = store.create("Strict Notes")
    vocal = proj.tracks[0]
    audio = proj.add_track(Track(name="Audio", type=TrackType.AUDIO))
    store.save(proj)
    client = TestClient(server_app.app)

    bool_note = client.post(
        f"/api/projects/{proj.id}/tracks/{vocal.id}/notes",
        json={"start_ticks": True, "duration_ticks": 480, "pitch": 60, "lyric": "啊"},
    )
    assert bool_note.status_code == 422

    audio_note = client.post(
        f"/api/projects/{proj.id}/tracks/{audio.id}/notes",
        json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "啊"},
    )
    assert audio_note.status_code == 422


def test_stale_put_preserves_external_note_and_undo_render_rollback_persists(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    proj = store.create("Concurrency")
    vt = proj.tracks[0]
    vt.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    store.save(proj)
    snap_a = store.get(proj.id)
    snap_a.updated_at = time.time() - 5.0

    current = store.get(proj.id)
    current.tracks[0].notes.append(Note(start_ticks=960, duration_ticks=480, pitch=67, lyric="星"))
    store.save(current)

    client = TestClient(server_app.app)
    conflict = client.put(
        f"/api/projects/{proj.id}",
        json=snap_a.model_dump(mode="json"),
        headers={"If-Match": str(snap_a.updated_at)},
    )
    assert conflict.status_code == 409

    merged = client.put(f"/api/projects/{proj.id}", json=snap_a.model_dump(mode="json"))
    assert merged.status_code == 200
    assert [n["lyric"] for n in merged.json()["tracks"][0]["notes"]] == ["你", "星"]

    # VRND-15: intentional undo rollback of track and vocal_clip render_revision persists
    cur2 = store.get(proj.id)
    vc = VocalClip(name="V1", start_ticks=0, duration_ticks=960, render_path="/renders/p/job_r2/c.wav", render_revision=2)
    cur2.tracks[0].vocal_clips = [vc]
    cur2.tracks[0].render_path = "/renders/p/job_r2/t.wav"
    cur2.tracks[0].render_revision = 2
    store.save(cur2)

    undo_payload = store.get(proj.id)
    undo_payload.updated_at = time.time() + 2.0
    undo_payload.render_job_awareness = {"job_r2": undo_payload.updated_at}
    undo_payload.tracks[0].render_revision = 1
    undo_payload.tracks[0].vocal_clips[0].render_revision = 1
    resp_undo = client.put(f"/api/projects/{proj.id}", json=undo_payload.model_dump(mode="json"))
    assert resp_undo.status_code == 200
    assert resp_undo.json()["tracks"][0]["render_revision"] == 1
    assert resp_undo.json()["tracks"][0]["vocal_clips"][0]["render_revision"] == 1


def test_downloader_zip_ratio_cap_and_redirect_allowlist(tmp_path: Path):
    bomb_zip = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("repo/big.bin", b"\x00" * (10 * 1024 * 1024))
    with pytest.raises(ValueError, match="compression ratio"):
        downloader._safe_extract_zip(bomb_zip, tmp_path / "out")

    with pytest.raises(ValueError, match="Blocked untrusted"):
        downloader._validate_github_download_url("http://127.0.0.1:9999/evil.zip")
    with pytest.raises(ValueError, match="Blocked untrusted"):
        downloader._validate_github_download_url("https://evil.example.com/archive.zip")
    assert downloader._validate_github_download_url("https://codeload.github.com/a/b/zip/HEAD").startswith("https://")


def test_logging_bootstrap_diagnostics_update_and_eventbus_hardening(tmp_path: Path):
    log_file = tmp_path / "bdf-studio.log"
    session = configure_desktop_logging(log_file, redirect_stdio=False)
    try:
        logging.getLogger("bdf_studio.test").error(
            "Leak ?token=QSECRET1 Bearer BSECRET2 token=BARE3 at D:\\SecretDir\\file.pt"
        )
    finally:
        session.close()
    disk_text = log_file.read_text(encoding="utf-8")
    for secret in ("QSECRET1", "BSECRET2", "BARE3", "SecretDir"):
        assert secret not in disk_text

    tail = read_log_tail(log_file)
    assert tail["path"] == "bdf-studio.log"
    assert "SecretDir" not in tail["content"]

    redacted_diag = redact_runtime_diagnostics(
        {
            "setup_commands": {
                "china_mirror": "python scripts/bootstrap_models.py --hf-endpoint https://hf-mirror.com --pypi-mirror https://pypi.tuna.tsinghua.edu.cn/simple"
            },
            "msg": r"Error at C:\Users\John Doe failed",
        }
    )
    assert "https://hf-mirror.com" in redacted_diag["setup_commands"]["china_mirror"]
    assert "https://pypi.tuna.tsinghua.edu.cn/simple" in redacted_diag["setup_commands"]["china_mirror"]
    assert "Doe" not in redacted_diag["msg"]

    assert version_is_newer("v0.6.0", "v0.6.0-rc1") is True
    assert version_is_newer("v0.6.0-rc1", "v0.6.0") is False

    # 0-byte model weights are not ready
    fake_root = tmp_path / "repo"
    ckpt = fake_root / "external/SoulX-Singer/pretrained_models/SoulX-Singer"
    ckpt.mkdir(parents=True)
    (fake_root / "external/SoulX-Singer/cli").mkdir(parents=True)
    (fake_root / "external/SoulX-Singer/cli/inference.py").write_text("# stub", encoding="utf-8")
    (ckpt / "model.pt").write_bytes(b"")
    (ckpt / "model-svc.pt").write_bytes(b"")
    models = {m["id"]: m for m in _collect_models_status(fake_root, tmp_path / "data")}
    assert models["soulx_singer"]["status"] != "ready"

    # BootstrapInstallManager redacts tokens from SSE logs and error
    bus = EventBus()
    mgr = BootstrapInstallManager(
        tmp_path,
        bus,
        command_builder=lambda **_kw: [
            sys.executable,
            "-c",
            "import sys; print('?token=SUPERSECRET123'); print('X-BDF-Studio-Token: HDRSECRET456'); sys.exit(3)",
        ],
    )
    mgr.start(profile="vocal", install_deps=False)
    deadline = time.time() + 10.0
    while time.time() < deadline and mgr.status_dict()["status"] == "running":
        time.sleep(0.05)
    st = mgr.status_dict()
    assert st["status"] == "failed"
    joined = "\n".join(st["logs"]) + "\n" + str(st["error"] or "")
    assert "SUPERSECRET123" not in joined
    assert "HDRSECRET456" not in joined

    # EventBus overflow marks resync_event, increments eviction counter, and wakes evicted subscriber
    async def check_overflow():
        eb = EventBus()
        q = eb.subscribe()
        for i in range(300):
            eb.publish("render_job", {"i": i})
        assert eb.overflow_evictions >= 1
        assert getattr(q, "overflowed", False) is True
        assert getattr(q, "resync_event", {}).get("type") == "resync_required"
        drained = 0
        while True:
            try:
                ev = await asyncio.wait_for(q.get(), timeout=0.5)
                assert ev["type"] == "render_job"
                drained += 1
            except asyncio.CancelledError:
                break
        assert drained == 256

    asyncio.run(check_overflow())

    # Handoff rejects .json download and omits raw host path in manifest
    hdir = tmp_path / "handoff"
    hdir.mkdir()
    svc = HandoffService(tmp_path / "hdata", background_watcher=False)
    svc.update_settings({"enabled": True, "directory": str(hdir)})
    wav = _make_wav(tmp_path / "h.wav", seconds=0.6)
    p = ProjectStore(tmp_path / "hp").create("HandoffCheck")
    t = p.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT))
    t.clips.append(AudioClip(path=str(wav), start_ticks=0, duration_ticks=480))
    pkg = export_handoff_package(p, hdir)
    manifest_text = Path(pkg["manifest_path"]).read_text(encoding="utf-8")
    assert str(hdir.resolve()) not in manifest_text
    with pytest.raises(ValueError, match="not permitted"):
        svc.validate_file_in_directory(pkg["manifest_path"])

    # Corrupt project blocks silent voice deletion
    vp_store = ProjectStore(tmp_path / "vp_projects")
    vlib = VoiceLibrary(tmp_path / "vlib")
    created_voice = vlib.create("custom.wav", io.BytesIO(wav.read_bytes()))
    (vp_store.root / "corrupt.bdfproj").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        delete_voice_with_project_cleanup(vp_store, vlib, created_voice.id)

import asyncio
import threading
import time
from pathlib import Path

import mido
import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from bdf_studio.core.desktop_files import (
    copy_file_atomic,
    dialog_paths,
    normalize_dialog_file_types,
    reveal_command,
    validate_export_target,
    validate_readable_file,
)
from bdf_studio.core.models import Note, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.templates import LocalTemplateLibrary
from bdf_studio.core.update_check import GitHubUpdateChecker, parse_version, version_is_newer
from bdf_studio.server import app as server_app


def test_dialog_file_types_and_paths_are_normalized():
    assert normalize_dialog_file_types(["  Audio   files (*.wav;*.mp3) ", "", 12, "Audio files (*.wav;*.mp3)"]) == ["Audio files (*.wav;*.mp3)"]
    assert dialog_paths(("/a.wav", "", "b.wav")) == ["/a.wav", "b.wav"]
    assert dialog_paths("/a.wav") == ["/a.wav"]
    assert dialog_paths(None) == []


def test_validate_readable_file_and_export_target(tmp_path):
    source = tmp_path / "in.wav"
    source.write_bytes(b"wav")
    assert validate_readable_file(str(source), {".wav"}) == source.resolve()
    with pytest.raises(ValueError, match="file type"):
        validate_readable_file(str(source), {".mid"})
    target = tmp_path / "out.wav"
    assert validate_export_target(str(target)) == target.resolve()
    with pytest.raises(ValueError, match="folder does not exist"):
        validate_export_target(str(tmp_path / "missing" / "out.wav"))
    with pytest.raises(ValueError, match="does not exist"):
        validate_readable_file(str(tmp_path / "missing.wav"))


def test_copy_file_atomic_overwrites_without_temp_residue(tmp_path):
    source = tmp_path / "source.bin"
    target = tmp_path / "target.bin"
    source.write_bytes(b"fresh")
    target.write_bytes(b"stale")
    assert copy_file_atomic(source, target) == target.resolve()
    assert target.read_bytes() == b"fresh"
    assert not list(tmp_path.glob("*.tmp"))


def test_reveal_command_selects_files_platform_appropriately(tmp_path):
    file_path = tmp_path / "song.wav"
    file_path.write_bytes(b"x")
    command, mode = reveal_command(file_path, system="windows")
    assert command[0] == "explorer.exe" and command[1].startswith("/select,") and mode == "select"
    command, mode = reveal_command(file_path, system="darwin")
    assert command[:2] == ["open", "-R"] and mode == "select"
    command, mode = reveal_command(file_path, system="linux")
    assert command == ["xdg-open", str(tmp_path)] and mode == "open"
    command, mode = reveal_command(tmp_path, system="linux")
    assert command == ["xdg-open", str(tmp_path)] and mode == "open"


def test_update_version_comparison_and_checker_states():
    assert parse_version("v0.3.0") == (0, 3, 0)
    assert parse_version("not-a-version") is None
    assert version_is_newer("v0.3.0", "0.2.1") is True
    assert version_is_newer("v0.2.1", "0.2.1") is False

    checker = GitHubUpdateChecker(
        current_version="0.2.1",
        fetcher=lambda _url, _timeout: {"tag_name": "v0.3.0", "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.3.0"},
    )
    started = checker.start()
    assert started["status"] in {"checking", "update_available"}
    deadline = time.time() + 2
    while time.time() < deadline and checker.status()["status"] == "checking":
        time.sleep(0.01)
    state = checker.status()
    assert state["status"] == "update_available"
    assert state["latest_version"] == "0.3.0"
    assert state["html_url"].endswith("/tag/v0.3.0")

    hostile = GitHubUpdateChecker(
        current_version="0.2.1",
        fetcher=lambda _url, _timeout: {"tag_name": "v0.3.0", "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases.evil.example/tag/v0.3.0"},
    )
    hostile.start()
    deadline = time.time() + 2
    while time.time() < deadline and hostile.status()["status"] == "checking":
        time.sleep(0.01)
    assert hostile.status()["html_url"] == "https://github.com/LiJiaHua1024/BDF-Studio/releases"

    failed = GitHubUpdateChecker(current_version="0.2.1", fetcher=lambda *_args: (_ for _ in ()).throw(OSError("offline")))
    failed.start()
    deadline = time.time() + 2
    while time.time() < deadline and failed.status()["status"] == "checking":
        time.sleep(0.01)
    assert failed.status()["status"] == "unavailable"


def test_update_checker_does_not_overlap_or_block_caller():
    release = threading.Event()

    def slow_fetch(_url, _timeout):
        release.wait(2)
        return {"tag_name": "v0.2.1", "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.1"}

    checker = GitHubUpdateChecker(current_version="0.2.1", fetcher=slow_fetch)
    started_at = time.monotonic()
    first = checker.start()
    elapsed = time.monotonic() - started_at
    assert elapsed < 0.5
    assert first["status"] == "checking"
    assert checker.start()["status"] == "checking"
    release.set()
    deadline = time.time() + 2
    while time.time() < deadline and checker.status()["status"] == "checking":
        time.sleep(0.01)
    assert checker.status()["status"] == "current"


def test_update_checker_uses_fresh_cache_unless_forced():
    calls = 0

    def fetch(_url, _timeout):
        nonlocal calls
        calls += 1
        return {"tag_name": "v0.2.1", "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.1"}

    checker = GitHubUpdateChecker(current_version="0.2.1", fetcher=fetch, cache_seconds=60)
    checker.start()
    deadline = time.time() + 2
    while time.time() < deadline and checker.status()["status"] == "checking":
        time.sleep(0.01)
    assert calls == 1
    cached = checker.start()
    assert cached["status"] == "current"
    time.sleep(0.05)
    assert calls == 1
    checker.start(force=True)
    deadline = time.time() + 2
    while time.time() < deadline and checker.status()["status"] == "checking":
        time.sleep(0.01)
    assert calls == 2


class _DesktopManagerStub:
    def __init__(self):
        self.security_token = "secret-token"
        self.open_calls = []
        self.save_calls = []
        self.reveal_calls = []
        self.close_actions = []

    def open_file_dialog(self, payload):
        self.open_calls.append(payload)
        return {"ok": True, "canceled": False, "paths": ["/tmp/in.wav"], "path": "/tmp/in.wav"}

    def save_file_dialog(self, payload):
        self.save_calls.append(payload)
        return {"ok": True, "canceled": False, "paths": ["/tmp/out.wav"], "path": "/tmp/out.wav"}

    def reveal_path(self, path):
        self.reveal_calls.append(path)
        return {"ok": True, "path": path, "mode": "select"}

    def resolve_close_request(self, action):
        self.close_actions.append(action)
        return {"ok": True, "closed": action != "cancel", "cancelled": action == "cancel"}


def _desktop_client(monkeypatch):
    manager = _DesktopManagerStub()
    monkeypatch.setattr(server_app, "_desktop_window_manager", manager)
    return TestClient(server_app.app), manager, {"x-bdf-studio-desktop-token": "secret-token"}


def test_desktop_dialog_reveal_and_close_endpoints_require_token(monkeypatch):
    client, manager, headers = _desktop_client(monkeypatch)
    assert client.post("/api/desktop/files/open", json={}).status_code == 403
    assert client.post("/api/desktop/files/open", json={}, headers={"x-bdf-studio-desktop-token": "wrong"}).status_code == 403
    # Legacy desktop token headers are no longer accepted after the hard purge
    legacy_header = "x-" + "open" + "ace-desktop-token"
    legacy_resp = client.post("/api/desktop/files/reveal", json={"path": "/tmp/legacy.wav"}, headers={legacy_header: "secret-token"})
    assert legacy_resp.status_code == 403
    manager.reveal_calls.clear()
    response = client.post("/api/desktop/files/open", json={"file_types": ["Audio files (*.wav)"]}, headers=headers)
    assert response.status_code == 200
    assert response.json()["path"] == "/tmp/in.wav"
    assert manager.open_calls[0]["file_types"] == ["Audio files (*.wav)"]

    manager.security_token = ""
    assert client.post("/api/desktop/files/open", json={}, headers=headers).status_code == 503
    manager.security_token = "secret-token"

    response = client.post("/api/desktop/files/reveal", json={"path": "/tmp/out.wav"}, headers=headers)
    assert response.status_code == 200 and response.json()["mode"] == "select"
    assert manager.reveal_calls == ["/tmp/out.wav"]

    response = client.post("/api/desktop/close/resolve", json={"action": "cancel"}, headers=headers)
    assert response.status_code == 200
    assert manager.close_actions == ["cancel"]

    response = client.post("/api/desktop/export", json={
        "project_id": "proj_1",
        "fmt": "mid",
        "target_path": "/tmp/out.mid",
    })
    assert response.status_code == 403


def test_desktop_export_copies_generated_artifact_to_target(monkeypatch, tmp_path):
    client, _manager, headers = _desktop_client(monkeypatch)
    source = tmp_path / "canonical.mid"
    target = tmp_path / "chosen.mid"
    target.write_bytes(b"stale")

    def fake_export(project_id, fmt, **kwargs):
        assert project_id == "proj_1" and fmt == "mid"
        assert kwargs["start_ticks"] == 0 and kwargs["end_ticks"] == 480
        source.write_bytes(b"fresh midi")
        return source

    monkeypatch.setattr(server_app, "_write_project_export", fake_export)
    response = client.post("/api/desktop/export", json={
        "project_id": "proj_1",
        "fmt": "mid",
        "target_path": str(target),
        "start_ticks": 0,
        "end_ticks": 480,
    }, headers=headers)
    assert response.status_code == 200, response.text
    assert target.read_bytes() == b"fresh midi"
    assert response.json()["path"] == str(target.resolve())
    assert not list(tmp_path.glob("*.tmp"))

    bad = client.post("/api/desktop/export", json={
        "project_id": "proj_1",
        "fmt": "mid",
        "target_path": str(tmp_path / "missing" / "x.mid"),
    }, headers=headers)
    assert bad.status_code == 422

    wrong_suffix = client.post("/api/desktop/export", json={
        "project_id": "proj_1",
        "fmt": "mid",
        "target_path": str(tmp_path / "chosen.exe"),
    }, headers=headers)
    assert wrong_suffix.status_code == 422
    assert "target type" in wrong_suffix.json()["detail"]


    wrong_video_container = client.post("/api/desktop/export", json={
        "project_id": "proj_1",
        "fmt": "video",
        "file_type": "webm",
        "target_path": str(tmp_path / "chosen.mp4"),
    }, headers=headers)
    assert wrong_video_container.status_code == 422


def _write_basic_midi(path: Path) -> Path:
    midi = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    midi.tracks.append(track)
    track.append(mido.Message("note_on", note=60, velocity=90, time=0))
    track.append(mido.Message("note_off", note=60, velocity=0, time=480))
    midi.save(path)
    return path


def test_desktop_project_midi_import_uses_real_importer(monkeypatch, tmp_path):
    client, _manager, headers = _desktop_client(monkeypatch)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    midi_path = _write_basic_midi(tmp_path / "旋律 melody.mid")
    response = client.post("/api/desktop/import/project", json={"kind": "midi", "path": str(midi_path)}, headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["title"] == "旋律 melody"
    assert payload["tracks"]
    assert store.get(payload["id"]).id == payload["id"]

    bad = client.post("/api/desktop/import/project", json={"kind": "midi", "path": str(tmp_path / "missing.mid")}, headers=headers)
    assert bad.status_code == 422


def test_desktop_export_uses_real_midi_exporter_before_atomic_copy(monkeypatch, tmp_path):
    client, _manager, headers = _desktop_client(monkeypatch)
    store = ProjectStore(tmp_path / "projects")
    exports = tmp_path / "exports"
    exports.mkdir()
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "EXPORTS", exports)
    project = store.create("Real MIDI export")
    project.tracks[0].notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la"))
    store.save(project)
    target = tmp_path / "chosen-output.mid"

    response = client.post("/api/desktop/export", json={
        "project_id": project.id,
        "fmt": "mid",
        "target_path": str(target),
    }, headers=headers)

    assert response.status_code == 200, response.text
    assert target.read_bytes().startswith(b"MThd")
    assert target.read_bytes() == (exports / project.id / "Real MIDI export.mid").read_bytes()


def test_desktop_audio_clip_import_copies_real_audio_into_uploads(monkeypatch, tmp_path):
    client, _manager, headers = _desktop_client(monkeypatch)
    store = ProjectStore(tmp_path / "projects")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "UPLOADS", uploads)
    project = store.create("Audio target")
    project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    store.save(project)

    source = tmp_path / "take one.wav"
    sf.write(str(source), np.zeros(2400, dtype=np.float32), 24000)
    response = client.post("/api/desktop/import/audio-clip", json={
        "project_id": project.id,
        "path": str(source),
        "start_ticks": 0,
    }, headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    clip_path = Path(payload["clip"]["path"])
    assert clip_path.parent == uploads.resolve()
    assert clip_path.is_file()
    assert payload["clip"]["duration_ticks"] > 0


def test_desktop_multi_audio_import_copies_each_file_into_media_store(monkeypatch, tmp_path):
    client, _manager, headers = _desktop_client(monkeypatch)
    store = ProjectStore(tmp_path / "projects")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "UPLOADS", uploads)
    project = store.create("Batch audio target")
    first = tmp_path / "first take.wav"
    second = tmp_path / "second take.wav"
    sf.write(str(first), np.zeros(1200, dtype=np.float32), 24000)
    sf.write(str(second), np.zeros(1200, dtype=np.float32), 24000)

    response = client.post("/api/desktop/import/audio-files", json={
        "project_id": project.id,
        "paths": [str(first), str(second)],
        "start_ticks": 0,
    }, headers=headers)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["files_imported"] == 2
    assert len(payload["clips"]) == 2
    for clip in payload["clips"]:
        assert Path(clip["path"]).parent == uploads.resolve()
        assert Path(clip["path"]).is_file()


def test_desktop_midi_clip_and_video_import_path_plumbing(monkeypatch, tmp_path):
    client, _manager, headers = _desktop_client(monkeypatch)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    project = store.create("Import target")
    midi_path = _write_basic_midi(tmp_path / "clip.mid")
    response = client.post("/api/desktop/import/midi-clips", json={
        "project_id": project.id,
        "path": str(midi_path),
        "start_ticks": 0,
    }, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["clips"]

    video = tmp_path / "score.mp4"
    video.write_bytes(b"not probed because importer is patched")
    calls = []

    class DummyClip:
        def model_dump(self, **_kwargs):
            return {"path": "copied.mp4"}

    def fake_import(target_project, source, media_root, start_ticks=0, label="", move_source=False):
        calls.append((target_project.id, source, media_root, start_ticks, label, move_source))
        return DummyClip()

    monkeypatch.setattr(server_app, "import_video_clip", fake_import)
    response = client.post("/api/desktop/import/video", json={
        "project_id": project.id,
        "path": str(video),
        "start_ticks": 240,
    }, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["clip"] == {"path": "copied.mp4"}
    assert calls[0][1] == video.resolve()
    assert calls[0][3] == 240
    assert calls[0][5] is False


def test_update_check_endpoint_is_explicit_and_nonblocking(monkeypatch):
    calls = []

    class CheckerStub:
        def status(self):
            return {"status": "idle", "current_version": "0.2.1"}

        def start(self, *, force=False):
            calls.append(force)
            return {"status": "checking", "current_version": "0.2.1"}

    monkeypatch.setattr(server_app, "update_checker", CheckerStub())
    client = TestClient(server_app.app)
    assert client.get("/api/system/update-check").json()["status"] == "idle"
    assert client.post("/api/system/update-check").json()["status"] == "checking"
    assert client.post("/api/system/update-check?force=true").json()["status"] == "checking"
    assert calls == [False, True]


def test_server_shutdown_cancels_render_queue_and_bootstrap(monkeypatch):
    calls = []

    class RenderStub:
        async def shutdown(self):
            calls.append("render")

    class BootstrapStub:
        def cancel(self):
            calls.append("bootstrap")
            return {"status": "cancelled"}

    monkeypatch.setattr(server_app, "render_service", RenderStub())
    monkeypatch.setattr(server_app, "bootstrap_manager", BootstrapStub())
    asyncio.run(server_app.shutdown_render_queue())
    assert calls == ["render", "bootstrap"]


def test_desktop_template_package_export_import_require_token_and_validate_paths(monkeypatch, tmp_path):
    client, _manager, headers = _desktop_client(monkeypatch)
    library = LocalTemplateLibrary(tmp_path / "templates", tmp_path / "instances")
    monkeypatch.setattr(server_app, "template_library", library)
    metadata = library.save_template(Project(title="Desktop Template Source"), "Desktop Template")

    target = tmp_path / "desktop-template.bdf-template.zip"
    export_payload = {"template_id": metadata["id"], "target_path": str(target)}
    assert client.post("/api/desktop/export/template", json=export_payload).status_code == 403
    assert client.post("/api/desktop/export/template", json=export_payload, headers={"x-bdf-studio-desktop-token": "wrong"}).status_code == 403
    wrong_target = dict(export_payload, target_path=str(tmp_path / "desktop-template.zip"))
    wrong_response = client.post("/api/desktop/export/template", json=wrong_target, headers=headers)
    assert wrong_response.status_code == 422

    response = client.post("/api/desktop/export/template", json=export_payload, headers=headers)
    assert response.status_code == 200, response.text
    assert target.is_file()
    assert response.json()["path"] == str(target.resolve())

    import_payload = {"path": str(target)}
    assert client.post("/api/desktop/import/template", json=import_payload).status_code == 403
    imported = client.post("/api/desktop/import/template", json=import_payload, headers=headers)
    assert imported.status_code == 200, imported.text
    assert imported.json()["imported_from_package"] is True
    assert imported.json()["id"] != metadata["id"], "importing beside the source template must allocate a collision-free id"

import asyncio
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from bdf_studio import cli, mcp_server
from bdf_studio.core.chords import create_default_chord_clip
from bdf_studio.core.models import Note, Project, RenderMode, Track, TrackType, VocalClip
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines.acemusic_flash import (
    MAX_PCM_FRAMES_PER_REQUEST,
    AceMusicFlashClient,
    FlashRequestError,
)
from bdf_studio.engines.vram import VRAMManager
from bdf_studio.server import app as server_app
from bdf_studio.server.render_service import RenderService


def _make_wav_bytes(duration_s: float = 0.6, sr: int = 48000) -> bytes:
    frames = max(480, int(round(duration_s * sr)))
    t = np.arange(frames, dtype=np.float32) / float(sr)
    stereo = np.stack([0.2 * np.sin(2.0 * np.pi * 440.0 * t), 0.2 * np.sin(2.0 * np.pi * 660.0 * t)], axis=1)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class _FakeFlashDaemon:
    def __init__(self) -> None:
        self.readiness = "cold"
        self.sessions: dict[str, dict] = {}
        self.wake_calls = 0
        self.actions: list[tuple[str, str]] = []
        self.retakes: list[tuple[str, dict]] = []
        self.wav_bytes = _make_wav_bytes()
        self.pcm_bytes = np.full((4800, 2), 0.25, dtype="<f4").tobytes()

        daemon = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send_json(self, code: int, payload: dict):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self) -> dict:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return {}
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                if path == "/api/identity":
                    self._send_json(200, {"service": "acemusic", "version": "1.0.0-test"})
                    return
                if path == "/api/info":
                    self._send_json(
                        200,
                        {
                            "readiness": daemon.readiness,
                            "busy": False,
                            "current": None,
                            "queued": [],
                            "lm_backend": "pytorch",
                            "flash_precision": "bf16",
                        },
                    )
                    return
                parts = [p for p in path.split("/") if p]
                if len(parts) >= 3 and parts[:2] == ["api", "sessions"]:
                    sid = parts[2]
                    sess = daemon.sessions.get(sid)
                    if not sess:
                        self._send_json(404, {"error": "session not found"})
                        return
                    if len(parts) == 3:
                        self._send_json(200, sess)
                        return
                    if parts[3] == "events":
                        qs = parse_qs(parsed.query)
                        since = int(qs.get("since", ["0"])[0])
                        events = [
                            {"seq": 1, "event": "metadata", "metadata": {"duration": 0.6}},
                            {"seq": 2, "event": "audio", "start": 0, "end": 4800},
                            {
                                "seq": 3,
                                # Real Flash emits `abc` rather than `abc_final` when the
                                # caller supplied the score to follow.
                                "event": "abc" if sess.get("score") else "abc_final",
                                "text": sess.get("score") or "",
                            },
                            *(
                                [{"seq": 4, "event": "stage_end", "stage": "abc", "reason": "given"}]
                                if sess.get("score")
                                else []
                            ),
                        ]
                        self._send_json(
                            200,
                            {
                                "status": sess["status"],
                                "events": [ev for ev in events if ev["seq"] > since],
                            },
                        )
                        return
                    if parts[3] == "pcm":
                        qs = parse_qs(parsed.query)
                        start = int(qs.get("start", ["0"])[0])
                        end = int(qs.get("end", ["0"])[0])
                        frames = max(1, min(len(daemon.pcm_bytes) // 8, end - start))
                        chunk = daemon.pcm_bytes[: frames * 8]
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        self.wfile.write(chunk)
                        return
                    if parts[3] == "wav":
                        self.send_response(200)
                        self.send_header("Content-Type", "audio/wav")
                        self.send_header("Content-Length", str(len(daemon.wav_bytes)))
                        self.end_headers()
                        self.wfile.write(daemon.wav_bytes)
                        return
                self._send_json(404, {"error": f"unknown path: {path}"})

            def do_POST(self):
                parsed = urlparse(self.path)
                path = parsed.path
                body = self._read_json()
                if path == "/api/model/wake":
                    daemon.wake_calls += 1
                    daemon.readiness = "ready"
                    self._send_json(200, {"readiness": "ready"})
                    return
                if path == "/api/sessions":
                    if not body.get("caption"):
                        self._send_json(400, {"error": "caption required"})
                        return
                    sid = f"flashsess_{len(daemon.sessions) + 1}"
                    sess = {
                        "id": sid,
                        "session_id": sid,
                        "status": "complete",
                        "caption": body["caption"],
                        "score": body.get("score"),
                        "lyrics": body.get("lyrics", ""),
                        "bpm": body.get("bpm"),
                        "keyscale": body.get("keyscale"),
                    }
                    daemon.sessions[sid] = sess
                    self._send_json(200, sess)
                    return
                parts = [p for p in path.split("/") if p]
                if len(parts) == 4 and parts[:2] == ["api", "sessions"]:
                    sid, action = parts[2], parts[3]
                    sess = daemon.sessions.get(sid)
                    if not sess:
                        self._send_json(404, {"error": "session not found"})
                        return
                    if action in {"pause", "resume", "stop"}:
                        daemon.actions.append((sid, action))
                        sess["status"] = "stopped" if action == "stop" else action
                        self._send_json(200, {"ok": True, "status": sess["status"]})
                        return
                    if action == "retake":
                        daemon.retakes.append((sid, body))
                        sess["status"] = "running"
                        self._send_json(200, {"ok": True, "status": "running"})
                        return
                self._send_json(404, {"error": f"unknown POST: {path}"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def fake_flash(monkeypatch, tmp_path: Path):
    daemon = _FakeFlashDaemon()
    projects_dir = tmp_path / "projects"
    renders_dir = tmp_path / "renders"
    uploads_dir = tmp_path / "uploads"
    exports_dir = tmp_path / "exports"
    for d in (projects_dir, renders_dir, uploads_dir, exports_dir):
        d.mkdir(parents=True, exist_ok=True)
    store = ProjectStore(projects_dir)
    service = RenderService(store, renders_dir)
    vram = VRAMManager()
    client = AceMusicFlashClient()

    monkeypatch.setenv("BDF_STUDIO_ACEMUSIC_URL", daemon.base_url)
    monkeypatch.setattr(server_app, "DATA", tmp_path)
    monkeypatch.setattr(server_app, "PROJECTS", projects_dir)
    monkeypatch.setattr(server_app, "RENDERS", renders_dir)
    monkeypatch.setattr(server_app, "UPLOADS", uploads_dir)
    monkeypatch.setattr(server_app, "EXPORTS", exports_dir)
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "render_service", service)
    monkeypatch.setattr(server_app, "flash_client", client)
    monkeypatch.setattr(server_app, "vram_manager", vram)

    monkeypatch.setattr(cli, "DATA", tmp_path)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    monkeypatch.setattr(mcp_server, "UPLOADS", uploads_dir)
    monkeypatch.setattr(mcp_server, "store", store)
    monkeypatch.setattr(mcp_server, "render_service", service)
    monkeypatch.setattr(mcp_server, "flash_client", client)
    monkeypatch.setattr(mcp_server, "vram_manager", vram)
    try:
        yield daemon, store, service, vram, tmp_path
    finally:
        asyncio.run(service.shutdown())
        daemon.close()


def _make_flash_project(store: ProjectStore) -> Project:
    proj = Project(title="Flash Song", bpm=120, ppq=480)
    vocal = proj.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    clip = VocalClip(name="Verse", start_ticks=0, duration_ticks=1920)
    vocal.vocal_clips = [clip]
    vocal.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="风", clip_id=clip.id),
        Note(start_ticks=480, duration_ticks=480, pitch=64, lyric="吹", clip_id=clip.id),
    ]
    create_default_chord_clip(proj, 0)
    store.save(proj)
    return proj


def test_flash_client_discovery_wake_eviction_and_validation(fake_flash):
    daemon, _store, _service, vram, _tmp = fake_flash
    evicted = []
    vram.register_eviction_hook("soulx-singer", lambda: evicted.append("soulx"))

    client = AceMusicFlashClient()
    st = client.status(force=True)
    assert st["available"] is True
    assert st["readiness"] == "cold"

    woken = client.wake(vram=vram)
    assert woken["readiness"] == "ready"
    assert daemon.wake_calls == 1
    assert evicted == ["soulx"]

    with pytest.raises(FlashRequestError, match="4096"):
        client.create_session(caption="pop", lyrics="a" * 4096)
    with pytest.raises(FlashRequestError, match="header"):
        client.create_session(caption="pop", score="not valid abc")
    with pytest.raises(FlashRequestError, match="exceeds"):
        client.fetch_pcm("flashsess_1", 0, MAX_PCM_FRAMES_PER_REQUEST + 1)


def test_flash_wait_download_uses_supplied_score_abc_event_as_final(fake_flash, tmp_path: Path):
    daemon, _store, _service, _vram, _tmp = fake_flash
    client = AceMusicFlashClient(base_url=daemon.base_url)
    score = "X:1\nK:C\nC4|"
    session = client.create_session(caption="pop", score=score)

    result = client.wait_and_download(session["id"], tmp_path / "flash.wav", timeout_s=5.0)

    assert result["status"] == "complete"
    assert result["abc_final"] == score


def test_flash_wait_download_does_not_treat_singleton_partial_abc_as_final(tmp_path: Path, monkeypatch):
    client = AceMusicFlashClient(base_url="http://127.0.0.1:23765")
    pages = iter(
        [
            {
                "status": "complete",
                "events": [
                    {"seq": 1, "event": "abc", "text": "X:1\nK:C\nC4"},
                    {"seq": 2, "event": "audio", "start": 0, "end": 4800},
                ],
            }
        ]
    )
    monkeypatch.setattr(client, "poll_events", lambda _sid, since=0: next(pages))
    monkeypatch.setattr(client, "download_audio", lambda _sid, path, fmt="wav": path)

    result = client.wait_and_download("session", tmp_path / "flash.wav", timeout_s=1.0)

    assert result["abc_final"] == ""


def test_flash_wait_download_does_not_treat_streamed_partial_abc_as_final(tmp_path: Path, monkeypatch):
    client = AceMusicFlashClient(base_url="http://127.0.0.1:23765")
    pages = iter(
        [
            {
                "status": "complete",
                "events": [
                    {"seq": 1, "event": "abc", "text": "X:1\nK:C\nC"},
                    {"seq": 2, "event": "abc", "text": "X:1\nK:C\nC4"},
                    {"seq": 3, "event": "audio", "start": 0, "end": 4800},
                ],
            }
        ]
    )
    monkeypatch.setattr(client, "poll_events", lambda _sid, since=0: next(pages))
    monkeypatch.setattr(client, "download_audio", lambda _sid, path, fmt="wav": path)

    result = client.wait_and_download("session", tmp_path / "flash.wav", timeout_s=1.0)

    assert result["abc_final"] == ""


def test_flash_rest_end_to_end_session_pcm_control_retake_and_import(fake_flash):
    daemon, store, _service, _vram, _tmp = fake_flash
    proj = _make_flash_project(store)

    rest = TestClient(server_app.app)
    res_status = rest.get("/api/flash/status")
    assert res_status.status_code == 200
    assert res_status.json()["available"] is True

    res_create = rest.post(
        f"/api/projects/{proj.id}/flash/sessions",
        json={"caption": "Mandarin pop ballad", "mode": "score", "include_chords": True},
    )
    assert res_create.status_code == 200
    created = res_create.json()
    sid = created["session"]["session_id"]
    assert daemon.wake_calls == 1
    assert "V: Vocal" in created["abc"]

    res_events = rest.get(f"/api/flash/sessions/{sid}/events?since=0")
    assert res_events.status_code == 200
    events = res_events.json()["events"]
    assert len(events) == 4
    assert events[-1] == {"seq": 4, "event": "stage_end", "stage": "abc", "reason": "given"}

    res_pcm = rest.get(f"/api/flash/sessions/{sid}/pcm?start=0&end=1000&mix=preview")
    assert res_pcm.status_code == 200
    assert len(res_pcm.content) == 8000

    assert rest.post(f"/api/flash/sessions/{sid}/control", json={"action": "pause"}).status_code == 200
    assert rest.post(f"/api/flash/sessions/{sid}/retake", json={"seconds": 2.0, "seed": 42}).status_code == 200
    assert daemon.actions[-1] == (sid, "pause")
    assert daemon.retakes[-1][1]["seconds"] == 2.0

    res_import = rest.post(
        f"/api/projects/{proj.id}/flash/sessions/{sid}/import",
        json={"track_name": "Flash Master", "start_ticks": 480, "split_stems": True},
    )
    assert res_import.status_code == 200
    imp = res_import.json()
    assert imp["track"]["name"] == "Flash Master"
    assert imp["clip"]["start_ticks"] == 480
    assert imp["separation_job"]["mode"] == RenderMode.SEPARATE.value


def test_flash_cli_and_mcp_roundtrip(fake_flash, capsys):
    _daemon, store, _service, _vram, tmp_path = fake_flash
    proj = _make_flash_project(store)

    cli.main(["flash", "wake"])
    wake_out = json.loads(capsys.readouterr().out)
    assert wake_out["readiness"] == "ready"

    wav_out = tmp_path / "cli_flash.wav"
    cli.main(
        [
            "flash",
            "generate",
            proj.id,
            "--caption",
            "Acoustic folk ballad",
            "--output",
            str(wav_out),
            "--import",
            "--track-name",
            "CLI Flash",
        ]
    )
    cli_res = json.loads(capsys.readouterr().out)
    assert wav_out.exists()
    assert cli_res["track"]["name"] == "CLI Flash"

    mcp_res = json.loads(mcp_server.flash_status())
    assert mcp_res["available"] is True

    mcp_gen = json.loads(
        asyncio.run(
            mcp_server.flash_generate_from_score(
                proj.id,
                caption="City pop",
                import_to_project=True,
                split_stems=False,
            )
        )
    )
    assert mcp_gen["track"]["type"] == "accompaniment"


def test_flash_windows_hint_parallel_discovery_and_non_vocal_cover(tmp_path, monkeypatch):
    import bdf_studio.engines.acemusic_flash as flash_mod
    from bdf_studio.engines.acemusic_flash import windows_flash_start_hint

    hint = windows_flash_start_hint()
    assert "VLLM_DISABLE_COMPILE_CACHE" in hint
    assert "VLLM_CACHE_ROOT" in hint
    assert "TORCHINDUCTOR_CACHE_DIR" in hint

    monkeypatch.setattr(flash_mod, "is_windows", lambda: True)
    monkeypatch.setenv("BDF_STUDIO_ACEMUSIC_URL", "")
    monkeypatch.setattr(flash_mod, "_is_acemusic_identity", lambda client, url: None)
    offline_client = AceMusicFlashClient()
    st = offline_client.status(force=True)
    assert st["available"] is False
    assert "VLLM_CACHE_ROOT" in st["windows_start_hint"]
    assert "VLLM_CACHE_ROOT" in st["error"]
    with pytest.raises(Exception, match="TORCHINDUCTOR_CACHE_DIR"):
        offline_client._require_base_url()

    # Parallel discovery must deterministically return the lowest matching port.
    monkeypatch.setattr(
        flash_mod,
        "_is_acemusic_identity",
        lambda client, url: {"service": "acemusic"} if url.endswith((":23770", ":23767")) else None,
    )
    assert offline_client.discover(force=True) == "http://127.0.0.1:23767"


def test_flash_cover_accepts_non_vocal_audio_track_and_names_flash_lanes(fake_flash, monkeypatch):
    from bdf_studio.core.models import AudioClip
    from bdf_studio.server.render_service import resolve_vocal2bgm_source

    _daemon, store, service, _vram, tmp_path = fake_flash
    proj = Project(title="Accomp Cover", bpm=120, ppq=480)
    guitar_audio = proj.add_track(Track(name="Guitar Audio", type=TrackType.AUDIO))
    src_wav = tmp_path / "guitar.wav"
    src_wav.write_bytes(_make_wav_bytes(0.6))
    guitar_clip = AudioClip(path=str(src_wav), start_ticks=0, duration_ticks=960)
    guitar_audio.clips.append(guitar_clip)
    store.save(proj)

    # Drive cover_job_id explicitly via service.run_music_generation below without
    # TestClient cancelling the background queue task on request exit.
    monkeypatch.setattr(service, "enqueue_job", lambda _job_id: None)
    rest = TestClient(server_app.app)
    res_cover = rest.post(
        f"/api/projects/{proj.id}/render/cover",
        json={
            "track_id": guitar_audio.id,
            "caption": "Synthwave remix",
            "music_backend": "flash",
        },
    )
    assert res_cover.status_code == 200, res_cover.text
    cover_job_id = res_cover.json()["id"]
    completed_cover = asyncio.run(service.run_music_generation(cover_job_id, res_cover.json()["source_audio"], "Synthwave remix"))
    assert completed_cover.status == "completed"
    updated = store.get(proj.id)
    cover_tracks = [t for t in updated.tracks if t.created_by_job_id == cover_job_id]
    assert len(cover_tracks) == 1
    assert cover_tracks[0].name == "Flash Cover"
    assert cover_tracks[0].clips[0].label == "Flash cover"

    t2m_job = service.create_job(proj.id, RenderMode.TEXT2MUSIC, caption="Ambient pad", duration_seconds=1.0, music_backend="flash")
    completed_t2m = asyncio.run(service.run_music_generation(t2m_job.id, None, "Ambient pad"))
    assert completed_t2m.status == "completed"
    bgm_tracks = [t for t in store.get(proj.id).tracks if t.created_by_job_id == t2m_job.id]
    assert len(bgm_tracks) == 1
    assert bgm_tracks[0].name == "Flash BGM"

    # Also confirm TrackType.ACCOMPANIMENT resolves cleanly when allow_any_track_audio=True.
    accomp_proj = Project(title="Bed Cover", bpm=120, ppq=480)
    accomp_track = accomp_proj.add_track(Track(name="Drum Bed", type=TrackType.ACCOMPANIMENT))
    accomp_clip = AudioClip(path=str(src_wav), start_ticks=0, duration_ticks=960)
    accomp_track.clips.append(accomp_clip)
    resolved_src, *_rest = resolve_vocal2bgm_source(
        accomp_proj,
        None,
        accomp_track.id,
        None,
        allow_any_track_audio=True,
    )
    assert resolved_src == str(src_wav)

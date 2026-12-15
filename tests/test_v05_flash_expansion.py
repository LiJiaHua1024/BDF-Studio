import asyncio
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from bdf_studio import mcp_server
from bdf_studio.core.chords import create_default_chord_clip
from bdf_studio.core.models import (
    AudioClip,
    Note,
    Project,
    RenderJobStatus,
    RenderMode,
    Track,
    TrackType,
    VideoClip,
    VocalClip,
)
from bdf_studio.core.video_composer import video_composer_range
from bdf_studio.engines.acemusic_flash import (
    AceMusicFlashClient,
    import_flash_session_to_project,
)
from bdf_studio.server import app as server_app
from bdf_studio.server.render_service import RenderService


def _make_pitched_wav_bytes(duration_s: float = 0.8, sr: int = 48000, hz: float = 330.0) -> bytes:
    frames = max(480, int(round(duration_s * sr)))
    t = np.arange(frames, dtype=np.float32) / float(sr)
    wave = 0.35 * np.sin(2.0 * np.pi * hz * t)
    stereo = np.stack([wave, wave], axis=1).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class _FakeFlashDaemon:
    def __init__(self) -> None:
        self.readiness = "ready"
        self.sessions: dict[str, dict] = {}
        self.created_bodies: list[dict] = []
        self.retakes: list[tuple[str, dict]] = []
        self.wav_bytes = _make_pitched_wav_bytes(duration_s=0.6, sr=48000)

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
                        },
                    )
                    return
                parts = [p for p in path.split("/") if p]
                if len(parts) == 3 and parts[:2] == ["api", "sessions"]:
                    sess = daemon.sessions.get(parts[2])
                    if not sess:
                        self._send_json(404, {"detail": "not found"})
                        return
                    self._send_json(200, sess)
                    return
                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "events":
                    sess = daemon.sessions.get(parts[2])
                    if not sess:
                        self._send_json(404, {"detail": "not found"})
                        return
                    self._send_json(200, {"status": "complete", "events": []})
                    return
                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "wav":
                    if parts[2] not in daemon.sessions:
                        self._send_json(404, {"detail": "not found"})
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(daemon.wav_bytes)))
                    self.end_headers()
                    self.wfile.write(daemon.wav_bytes)
                    return
                self._send_json(404, {"detail": "not found"})

            def do_POST(self):
                parts = [p for p in urlparse(self.path).path.split("/") if p]
                body = self._read_json()
                if parts == ["api", "model", "wake"]:
                    daemon.readiness = "ready"
                    self._send_json(200, {"status": "ready"})
                    return
                if parts == ["api", "sessions"]:
                    daemon.created_bodies.append(body)
                    sid = f"flash_{len(daemon.sessions) + 1}"
                    sess = {
                        "id": sid,
                        "session_id": sid,
                        "status": "complete",
                        "total_seconds": float(body.get("duration") or 12.0),
                        "rendered_seconds": float(body.get("duration") or 12.0),
                    }
                    daemon.sessions[sid] = sess
                    self._send_json(200, sess)
                    return
                if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "retake":
                    sid = parts[2]
                    daemon.retakes.append((sid, body))
                    next_sid = f"{sid}_retake_{len(daemon.retakes)}"
                    sess = {
                        "id": next_sid,
                        "session_id": next_sid,
                        "status": "queued",
                        "abc_prefix": body.get("abc_prefix"),
                        "seconds": body.get("seconds"),
                    }
                    daemon.sessions[next_sid] = sess
                    self._send_json(200, sess)
                    return
                self._send_json(404, {"detail": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def test_video_composer_and_render_job_flash_limits(tmp_path):
    from bdf_studio.core.project_store import ProjectStore

    project = Project(title="Long score")
    video_path = tmp_path / "dummy.mp4"
    video_path.write_bytes(b"")
    # 240s @ 120 BPM (960 ticks/sec) = 230400 ticks
    project.video_track.clip = VideoClip(
        path=str(video_path),
        start_ticks=0,
        duration_ticks=project.seconds_to_ticks(240.0),
        duration_seconds=240.0,
        width=640,
        height=360,
    )

    with pytest.raises(ValueError, match="180-second"):
        video_composer_range(project, use_loop=False, backend="auto")
    with pytest.raises(ValueError, match="180-second"):
        video_composer_range(project, use_loop=False, backend="acestep")

    flash_range = video_composer_range(project, use_loop=False, backend="flash")
    assert flash_range["duration_seconds"] == pytest.approx(240.0)

    store = ProjectStore(tmp_path / "projects")
    saved = store.create("VideoFlash")
    service = RenderService(store, tmp_path / "renders")

    with pytest.raises(ValueError, match="180 seconds"):
        service.create_job(saved.id, RenderMode.TEXT2MUSIC, caption="epic", duration_seconds=240.0, music_backend="acestep")

    job = service.create_job(saved.id, RenderMode.TEXT2MUSIC, caption="epic score", duration_seconds=240.0, music_backend="flash")
    assert job.music_backend == "flash"
    assert job.engine == "ACE Music v1 Flash"

    with pytest.raises(ValueError, match="music_backend applies only"):
        service.create_job(saved.id, RenderMode.SEPARATE, source_audio=str(video_path), music_backend="flash")


def test_render_service_flash_routing_for_text2music_and_music_enhance(tmp_path):
    from bdf_studio.core.project_store import ProjectStore

    daemon = _FakeFlashDaemon()
    try:
        store = ProjectStore(tmp_path / "projects")
        project = store.create("FlashRouting")
        vocal = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
        vocal.vocal_clips.append(
            VocalClip(
                start_ticks=0,
                duration_ticks=1920,
                notes=[
                    Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="春"),
                    Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="风"),
                ],
            )
        )
        project.chord_track.clips.append(create_default_chord_clip(project, 0))
        src_wav = tmp_path / "bed.wav"
        src_wav.write_bytes(_make_pitched_wav_bytes(duration_s=2.0, sr=48000))
        bed = project.add_track(Track(name="Bed", type=TrackType.AUDIO))
        bed.clips.append(AudioClip(path=str(src_wav), start_ticks=0, duration_ticks=project.seconds_to_ticks(2.0)))
        store.save(project)

        flash_client = AceMusicFlashClient(base_url=daemon.base_url)
        service = RenderService(store, tmp_path / "renders", flash_client=flash_client)

        t2m_job = service.create_job(
            project.id,
            RenderMode.TEXT2MUSIC,
            caption="warm cinematic underscore",
            duration_seconds=1.5,
            arrangement_start_ticks=0,
            music_backend="flash",
        )
        completed_t2m = asyncio.run(service.run_music_generation(t2m_job.id, None, t2m_job.caption))
        assert completed_t2m.status == RenderJobStatus.COMPLETED, f"t2m error={completed_t2m.error!r} msg={completed_t2m.message!r}"
        assert completed_t2m.engine == "ACE Music v1 Flash"
        t2m_info = sf.info(completed_t2m.output_path)
        assert abs(t2m_info.frames - int(round(1.5 * t2m_info.samplerate))) <= 1

        enh_job = service.create_music_enhancement_job(
            project.id,
            start_s=0.0,
            end_s=2.0,
            caption="studio strings arrangement",
            lyrics="",
            consistency=0.7,
            key_override="C major",
            music_backend="flash",
        )
        completed_enh = asyncio.run(service.run_music_generation(enh_job.id, enh_job.source_audio, enh_job.caption, 0.0, 2.0))
        assert completed_enh.status == RenderJobStatus.COMPLETED, f"enh error={completed_enh.error!r} msg={completed_enh.message!r}"
        assert completed_enh.engine == "ACE Music v1 Flash"
        enh_info = sf.info(completed_enh.output_path)
        # Sample-aligned exact 2.0s duration for A/B compare
        assert abs(enh_info.frames - int(round(2.0 * enh_info.samplerate))) <= 1
        assert any(body.get("score") for body in daemon.created_bodies)
    finally:
        daemon.close()


def test_flash_retake_abc_prefix_and_extract_vocal_midi_flow(tmp_path, monkeypatch):
    daemon = _FakeFlashDaemon()
    daemon.wav_bytes = _make_pitched_wav_bytes(duration_s=1.0, sr=48000, hz=440.0)
    try:
        store_root = tmp_path / "stores"
        monkeypatch.setattr(server_app.store, "root", store_root)
        monkeypatch.setattr(mcp_server.store, "root", store_root)
        monkeypatch.setattr(server_app, "UPLOADS", tmp_path / "uploads")
        flash_client = AceMusicFlashClient(base_url=daemon.base_url)
        service = RenderService(server_app.store, tmp_path / "renders", flash_client=flash_client)
        monkeypatch.setattr(server_app, "render_service", service)
        monkeypatch.setattr(server_app, "flash_client", flash_client)

        client = TestClient(server_app.app)
        project_data = client.post("/api/projects", json={"title": "Flash V05"}).json()
        pid = project_data["id"]

        # Create initial Flash session & retake with abc_prefix
        sess_res = client.post(
            f"/api/projects/{pid}/flash/sessions",
            json={"caption": "acoustic ballad", "mode": "prompt", "use_abc": False, "duration": 4.0},
        )
        assert sess_res.status_code == 200
        sid = sess_res.json()["session"]["id"]

        # Start generation -> also check events path worked above; wait until we check complete state
        bad_retake = client.post(f"/api/flash/sessions/{sid}/retake", json={"abc_prefix": "X:1\nK:C\nC4|", "unknown_field": 1})
        assert bad_retake.status_code == 422

        ok_retake = client.post(
            f"/api/flash/sessions/{sid}/retake",
            json={"abc_prefix": "X:1\nK:C\nC4 D4|", "seed": 42},
        )
        assert ok_retake.status_code == 200
        assert ok_retake.json()["abc_prefix"] == "X:1\nK:C\nC4 D4|"
        assert daemon.retakes[-1][1]["abc_prefix"] == "X:1\nK:C\nC4 D4|"

        # REST StrictRequestModel rejections for new Stage 1 fields
        bad_vc = client.post(
            f"/api/projects/{pid}/video-composer/sessions/missing/generate-music",
            json={"prompt": "test", "backend": "invalid_engine"},
        )
        assert bad_vc.status_code == 422
        bad_import = client.post(
            f"/api/projects/{pid}/flash/sessions/{sid}/import",
            json={"extract_vocal_midi": True, "extra_bad": 1},
        )
        assert bad_import.status_code == 422

        # Import session with extract_vocal_midi=True and run separation
        imported = import_flash_session_to_project(
            flash_client,
            server_app.store,
            service,
            pid,
            sid,
            tmp_path / "uploads",
            track_name="Flash Lead",
            split_stems=False,
            extract_vocal_midi=True,
        )
        sep_job = imported["separation_job"]
        assert sep_job is not None
        assert sep_job.auto_extract_vocal_midi is True

        # Replace stem separator with a pitched vocal stem producer
        class _PitchedSeparator:
            def separate(self, source_audio: Path, output_dir: Path, cancellation=None, progress=None):
                output_dir.mkdir(parents=True, exist_ok=True)
                v_path = output_dir / "vocals.wav"
                i_path = output_dir / "no_vocals.wav"
                v_path.write_bytes(_make_pitched_wav_bytes(duration_s=1.0, sr=48000, hz=440.0))
                i_path.write_bytes(_make_pitched_wav_bytes(duration_s=1.0, sr=48000, hz=220.0))
                return v_path, i_path

        service.stem_separator = _PitchedSeparator()
        service.fixture_mode = False
        completed_sep = asyncio.run(service.run_separation(sep_job.id, sep_job.source_audio or ""))
        assert completed_sep.status == RenderJobStatus.COMPLETED
        assert "extracted vocal MIDI" in completed_sep.message

        updated_project = server_app.store.get(pid)
        extracted_tracks = [
            t for t in updated_project.tracks
            if t.type == TrackType.VOCAL and t.created_by_job_id == sep_job.id
        ]
        assert len(extracted_tracks) == 1
        assert len(extracted_tracks[0].active_vocal_notes()) >= 1
        sep_meta = updated_project.metadata["stem_separations"][-1]
        assert sep_meta["extracted_vocal_track_id"] == extracted_tracks[0].id
    finally:
        daemon.close()

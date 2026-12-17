from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
import yaml
from fastapi.testclient import TestClient

from bdf_studio import cli, mcp_server
from bdf_studio.core import platform_utils, project_locks, voice_operations
from bdf_studio.core.models import (
    AudioClip,
    Note,
    Phoneme,
    Project,
    Track,
    TrackType,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.voice_library import VoiceLibrary
from bdf_studio.engines import processes
from bdf_studio.engines.processes import CancellationToken, JobCancelled
from bdf_studio.engines.speech import PiperSpeechEngine
from bdf_studio.exporters.midi_lrc import export_midi
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.importers.svp import import_svp
from bdf_studio.importers.ustx import import_ustx
from bdf_studio.server import app as server_app
from bdf_studio.server.render_service import RenderService
from scripts import bootstrap_models


class _DesktopManagerStub:
    def __init__(self):
        self.security_token = "secret-token"


def _wav_bytes(seconds: float = 0.6, sr: int = 24000) -> io.BytesIO:
    buf = io.BytesIO()
    t = np.arange(int(seconds * sr)) / sr
    sf.write(buf, 0.1 * np.sin(2 * np.pi * 220 * t), sr, format="WAV", subtype="PCM_16")
    buf.seek(0)
    return buf


def _setup_client(monkeypatch, tmp_path: Path) -> tuple[TestClient, ProjectStore, RenderService]:
    data = tmp_path / "data"
    projects_dir = data / "projects"
    renders_dir = data / "renders"
    uploads_dir = data / "uploads"
    for folder in (projects_dir, renders_dir, uploads_dir):
        folder.mkdir(parents=True, exist_ok=True)
    store = ProjectStore(projects_dir)
    service = RenderService(store, renders_dir)
    monkeypatch.setattr(server_app, "DATA", data)
    monkeypatch.setattr(server_app, "PROJECTS", projects_dir)
    monkeypatch.setattr(server_app, "RENDERS", renders_dir)
    monkeypatch.setattr(server_app, "UPLOADS", uploads_dir)
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "render_service", service)
    monkeypatch.setattr(server_app, "_desktop_window_manager", _DesktopManagerStub())
    return TestClient(server_app.app), store, service


def test_export_ustx_handles_cross_drive_relpath_valueerror(monkeypatch, tmp_path: Path):
    source_wav = tmp_path / "backing.wav"
    source_wav.write_bytes(_wav_bytes(0.4).getvalue())

    project = Project(title="CrossDrive USTX", bpm=120, ppq=480)
    audio_track = project.add_track(Track(name="Backing", type=TrackType.AUDIO))
    audio_track.clips.append(AudioClip(path=str(source_wav), start_ticks=0, duration_ticks=480, label="Backing"))
    out_ustx = tmp_path / "out.ustx"

    def raise_cross_drive(*_args, **_kwargs):
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr("bdf_studio.exporters.ustx.os.path.relpath", raise_cross_drive)
    result = export_ustx(project, out_ustx)
    assert result.exists()
    parsed = yaml.safe_load(result.read_text(encoding="utf-8"))
    assert parsed["wave_parts"][0]["relative_path"] == str(source_wav)


def test_import_ufdata_invalid_time_signature_returns_422(monkeypatch, tmp_path: Path):
    client, _store, _service = _setup_client(monkeypatch, tmp_path)
    ufdata = {
        "formatVersion": 1,
        "project": {
            "name": "Bad Signature",
            "tempos": [{"tickPosition": 0, "bpm": 120.0}],
            "timeSignatures": [{"measurePosition": 0, "numerator": 6, "denominator": 6}],
            "tracks": [],
        },
    }
    res = client.post(
        "/api/import/ufdata",
        files={"file": ("bad.ufdata", json.dumps(ufdata).encode("utf-8"), "application/json")},
    )
    assert res.status_code == 422, res.text


def test_delete_voice_and_cli_acquire_project_mutation_lock(monkeypatch, tmp_path: Path):
    data = tmp_path / "data"
    projects_dir = data / "projects"
    library = VoiceLibrary(data / "voices")
    store = ProjectStore(projects_dir)
    voice = library.create("Lead Singer.wav", _wav_bytes(0.5))

    proj = Project(title="Initial Title")
    track = proj.add_track(Track(name="Lead", type=TrackType.VOCAL, voice_id=voice.id, reference_voice_path=voice.path))
    store.save(proj)

    locked_ids: list[str] = []
    real_lock = project_locks.project_mutation_lock

    @contextmanager
    def spy_voice_lock(lock_store, project_id: str):
        locked_ids.append(f"voice:{project_id}")
        # Simulate another writer updating the title on disk just before lock entry.
        fresh = lock_store.get(project_id)
        fresh.title = "Concurrent Edit Title"
        lock_store.save(fresh)
        with real_lock(lock_store, project_id):
            yield

    monkeypatch.setattr(voice_operations, "project_mutation_lock", spy_voice_lock)
    # Force stale snapshot from scan_voice_usage to prove reload inside lock runs.
    stale_proj = store.get(proj.id)
    stale_track = stale_proj.track(track.id)
    monkeypatch.setattr(voice_operations, "scan_voice_usage", lambda _s, _v: [(stale_proj, stale_track)])

    result = voice_operations.delete_voice_with_project_cleanup(store, library, voice.id, unassign=True)
    assert result["unassigned"] == 1
    assert f"voice:{proj.id}" in locked_ids
    reloaded = store.get(proj.id)
    assert reloaded.title == "Concurrent Edit Title"
    assert reloaded.track(track.id).voice_id == ""
    assert reloaded.track(track.id).reference_voice_path is None

    # CLI non-async project commands also run inside project_mutation_lock using dynamic cli.DATA.
    cli_locks: list[str] = []

    @contextmanager
    def spy_cli_lock(lock_store, project_id: str):
        cli_locks.append(f"{Path(lock_store.root).resolve()}:{project_id}")
        with real_lock(lock_store, project_id):
            yield

    monkeypatch.setattr(cli, "DATA", data)
    monkeypatch.setattr(cli, "project_mutation_lock", spy_cli_lock)
    cli.main(["organize-project", proj.id, "--tags", "qa,lock"])
    assert cli_locks == [f"{projects_dir.resolve()}:{proj.id}"]
    assert store.get(proj.id).metadata["tags"] == ["qa", "lock"]


def test_mcp_add_note_enforces_monophony_and_diffsinger_flexibility(monkeypatch, tmp_path: Path):
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    monkeypatch.setattr(mcp_server, "DATA", data)

    proj = Project(title="MCP Note Validation", bpm=120, ppq=480)
    vocal = proj.add_track(Track(name="SoulX Vocal", type=TrackType.VOCAL, language="zh"))
    vocal.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))

    ds = proj.add_track(Track(name="DS Vocal", type=TrackType.VOCAL, language="ja", vocal_engine="diffsinger"))
    ds.add_note(
        Note(
            start_ticks=0,
            duration_ticks=480,
            pitch=62,
            lyric="あ",
            phonemes=[Phoneme(symbol="a", start_ms=45.0, duration_ms=455.0, is_vowel=True, locked=True)],
        )
    )
    store.save(proj)

    with pytest.raises(ValueError, match="overlap"):
        mcp_server.add_note(proj.id, vocal.id, 240, 480, 62, "好")

    added_json = mcp_server.add_note(proj.id, ds.id, 480, 480, 64, "い")
    added = json.loads(added_json)
    assert added["start_ticks"] == 480
    assert len(store.get(proj.id).track(ds.id).notes) == 2


def test_ustx_and_svp_importers_sort_out_of_order_tempos_and_meters(tmp_path: Path):
    ustx_path = tmp_path / "unsorted.ustx"
    ustx_payload = {
        "name": "Unsorted USTX",
        "tempos": [{"position": 1920, "bpm": 150.0}, {"position": 0, "bpm": 95.0}],
        "time_signatures": [
            {"bar_position": 3, "beat_per_bar": 3, "beat_unit": 4},
            {"bar_position": 0, "beat_per_bar": 5, "beat_unit": 4},
        ],
        "tracks": [{}],
        "voice_parts": [],
    }
    ustx_path.write_text(yaml.safe_dump(ustx_payload), encoding="utf-8")
    imported_ustx = import_ustx(ustx_path)
    assert imported_ustx.bpm == pytest.approx(95.0)
    assert [(pt.ticks, pt.bpm) for pt in imported_ustx.tempo_map] == [(0, 95.0), (1920, 150.0)]
    assert (imported_ustx.time_signature.numerator, imported_ustx.time_signature.denominator) == (5, 4)
    assert [(pt.bar, pt.numerator, pt.denominator) for pt in imported_ustx.signature_map] == [(3, 3, 4)]

    svp_path = tmp_path / "unsorted.svp"
    svp_payload = {
        "version": 153,
        "time": {
            "meter": [
                {"index": 2, "numerator": 3, "denominator": 4},
                {"index": 0, "numerator": 6, "denominator": 8},
            ],
            "tempo": [
                {"position": 1411200000, "bpm": 145.0},
                {"position": 0, "bpm": 88.0},
            ],
        },
        "library": [],
        "tracks": [],
    }
    svp_path.write_text(json.dumps(svp_payload), encoding="utf-8")
    imported_svp = import_svp(svp_path)
    assert imported_svp.bpm == pytest.approx(88.0)
    assert [(pt.ticks, pt.bpm) for pt in imported_svp.tempo_map] == [(0, 88.0), (960, 145.0)]
    assert (imported_svp.time_signature.numerator, imported_svp.time_signature.denominator) == (6, 8)
    assert [(pt.bar, pt.numerator, pt.denominator) for pt in imported_svp.signature_map] == [(2, 3, 4)]


def test_async_audio_import_endpoints_offload_to_thread(monkeypatch, tmp_path: Path):
    client, store, _service = _setup_client(monkeypatch, tmp_path)
    proj = Project(title="Threaded Import")
    audio_track = proj.add_track(Track(name="Audio", type=TrackType.AUDIO))
    store.save(proj)

    thread_calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(func, *args, **kwargs):
        thread_calls.append(getattr(func, "__name__", repr(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(server_app.asyncio, "to_thread", spy_to_thread)

    res_clip = client.post(
        f"/api/projects/{proj.id}/clips/import",
        data={"start_ticks": "0", "track_id": audio_track.id},
        files={"file": ("clip1.wav", _wav_bytes(0.4).getvalue(), "audio/wav")},
    )
    assert res_clip.status_code == 200, res_clip.text

    res_batch = client.post(
        f"/api/projects/{proj.id}/import-audio-files",
        data={"start_ticks": "480", "track_id": audio_track.id},
        files=[("files", ("clip2.wav", _wav_bytes(0.4).getvalue(), "audio/wav"))],
    )
    assert res_batch.status_code == 200, res_batch.text

    # 1-note MIDI for mixed batch
    midi_proj = Project(title="MIDI Seed", bpm=120, ppq=480)
    midi_track = midi_proj.add_track(Track(name="Lead", type=TrackType.VOCAL))
    midi_track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la"))
    midi_path = tmp_path / "lead.mid"
    export_midi(midi_proj, midi_path)

    res_mixed = client.post(
        f"/api/projects/{proj.id}/import-arrangement-files",
        data={"start_ticks": "0"},
        files=[
            ("files", ("mix.wav", _wav_bytes(0.4).getvalue(), "audio/wav")),
            ("files", ("lead.mid", midi_path.read_bytes(), "audio/midi")),
        ],
    )
    assert res_mixed.status_code == 200, res_mixed.text
    assert "_apply_clip_import" in thread_calls
    assert "_apply_audio_batch_import" in thread_calls
    assert "_apply_mixed_import" in thread_calls


def test_bootstrap_torch_probe_uses_subprocess_not_in_process_import(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap_models, "is_windows", lambda: True)
    monkeypatch.setattr(bootstrap_models, "find_nvidia_smi", lambda: tmp_path / "nvidia-smi.exe")

    probe_cmds: list[list[str]] = []
    pip_cmds: list[list[str]] = []

    def fake_subprocess_run(cmd, **_kwargs):
        probe_cmds.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps({"installed": True, "cuda": False, "capability": [8, 9]}),
            stderr="",
        )

    monkeypatch.setattr(bootstrap_models.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(bootstrap_models, "run", lambda cmd, **_kw: pip_cmds.append([str(c) for c in cmd]))
    monkeypatch.delitem(sys.modules, "torch", raising=False)

    assert bootstrap_models._cuda_compute_capability() == (8, 9)
    replaced = bootstrap_models._ensure_windows_cuda_torch("https://download.pytorch.org/whl/cu124")
    assert replaced is True
    assert len(probe_cmds) == 2
    assert probe_cmds[0][:2] == [sys.executable, "-c"]
    assert any("uninstall" in cmd and "torch" in cmd for cmd in pip_cmds)
    assert any("install" in cmd and "--index-url" in cmd for cmd in pip_cmds)


def test_windows_no_window_flags_present_when_windows(monkeypatch):
    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)
    monkeypatch.setattr(processes, "is_windows", lambda: True)
    monkeypatch.setattr(platform_utils.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(processes.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(processes.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)

    assert platform_utils.subprocess_no_window_kwargs() == {"creationflags": 0x08000000}
    popen_flags = processes.popen_kwargs()["creationflags"]
    assert popen_flags & 0x08000000 == 0x08000000
    assert popen_flags & 0x00000200 == 0x00000200


def test_piper_download_voice_delegates_to_run_cancellable(monkeypatch, tmp_path: Path):
    engine = PiperSpeechEngine(tmp_path / "voices")
    seen_tokens: list[CancellationToken | None] = []

    def fake_ok(cmd, token=None, **kwargs):
        seen_tokens.append(token)
        assert kwargs.get("timeout") == 300
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr("bdf_studio.engines.speech.run_cancellable", fake_ok)
    tok = CancellationToken()
    engine._download_voice("en_US-lessac-medium", cancellation=tok)
    assert seen_tokens == [tok]

    def fake_timeout(cmd, token=None, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 300))

    monkeypatch.setattr("bdf_studio.engines.speech.run_cancellable", fake_timeout)
    with pytest.raises(RuntimeError, match="timed out"):
        engine._download_voice("en_US-lessac-medium", cancellation=tok)

    def fake_cancel(cmd, token=None, **kwargs):
        raise JobCancelled("cancelled")

    monkeypatch.setattr("bdf_studio.engines.speech.run_cancellable", fake_cancel)
    with pytest.raises(JobCancelled):
        engine._download_voice("en_US-lessac-medium", cancellation=tok)


def test_import_audio_clip_locks_and_reloads_preserving_concurrent_edit(monkeypatch, tmp_path: Path):
    client, store, _service = _setup_client(monkeypatch, tmp_path)
    proj = Project(title="Initial Title", bpm=120.0, ppq=480)
    audio_track = proj.add_track(Track(name="Audio", type=TrackType.AUDIO))
    store.save(proj)

    def _concurrent_edit_during_analyze(project_arg, clip_arg):
        concurrent = store.get(proj.id)
        concurrent.title = "Concurrently Updated Title"
        concurrent.tracks[0].notes.append(Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="la"))
        store.save(concurrent)
        clip_arg.beat_times = [0.25]
        clip_arg.downbeat_times = [0.25]

    monkeypatch.setattr(server_app, "auto_analyze_long_clip_tempo", _concurrent_edit_during_analyze)

    res = client.post(
        f"/api/projects/{proj.id}/clips/import",
        data={"start_ticks": "480", "track_id": audio_track.id},
        files={"file": ("take.wav", _wav_bytes(0.5).getvalue(), "audio/wav")},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["project"]["title"] == "Concurrently Updated Title"
    assert len(payload["project"]["tracks"][0]["clips"]) == 1
    assert len(payload["project"]["tracks"][0]["notes"]) == 1

    persisted = store.get(proj.id)
    assert persisted.title == "Concurrently Updated Title"
    assert len(persisted.tracks[0].clips) == 1
    assert len(persisted.tracks[0].notes) == 1


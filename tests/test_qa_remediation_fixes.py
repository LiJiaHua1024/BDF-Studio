import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from bdf_studio.core import runtime_diagnostics
from bdf_studio.core.models import (
    EnvelopePoint,
    Note,
    Phoneme,
    Project,
    RenderJobStatus,
    RenderMode,
    Track,
    VocalClip,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.server import app as server_app
from bdf_studio.server.render_service import RenderService, _has_singable_content
from scripts import bootstrap_models


def test_blank_lyric_vocal_render_blocked_across_create_job_api_and_worker(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    service = RenderService(store, tmp_path / "renders")
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "render_service", service)

    proj = Project(title="Blank Lyrics Test", bpm=120, ppq=480)
    track = proj.add_track(Track(name="Lead Vocal", language="en"))
    clip = VocalClip(name="Phrase", start_ticks=0, duration_ticks=1920)
    track.vocal_clips = [clip]
    track.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="", clip_id=clip.id),
        Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="-", clip_id=clip.id),
    ]
    store.save(proj)

    assert _has_singable_content(track.notes) is False

    try:
        client = TestClient(server_app.app)
        res = client.post(
            f"/api/projects/{proj.id}/render/vocal",
            json={"track_id": track.id},
        )
        assert res.status_code == 422
        assert "lyrics or phonemes" in res.json()["detail"]

        # Direct worker defense in depth also fails cleanly if blank notes slip in later.
        track.notes[0].lyric = "la"
        store.save(proj)
        assert _has_singable_content(track.notes) is True
        job = service.create_job(proj.id, RenderMode.SVS_SCORE, track.id)

        mutated = store.get(proj.id)
        mutated.track(track.id).notes[0].lyric = ""
        store.save(mutated)
        failed = asyncio.run(service.run_vocal_render(job.id))
        assert failed.status == RenderJobStatus.FAILED
        assert "lyrics or phonemes" in failed.error

        # Phoneme-only singable note (without text lyric) is still permitted.
        mutated2 = store.get(proj.id)
        mutated2.track(track.id).notes[0].phonemes = [
            Phoneme(symbol="l", start_ms=0.0, duration_ms=100.0, is_vowel=False),
            Phoneme(symbol="a", start_ms=100.0, duration_ms=400.0, is_vowel=True),
        ]
        store.save(mutated2)
        assert _has_singable_content(mutated2.track(track.id).notes) is True
        ok_job = service.create_job(proj.id, RenderMode.SVS_SCORE, track.id)
        completed = asyncio.run(service.run_vocal_render(ok_job.id))
        assert completed.status == RenderJobStatus.COMPLETED
    finally:
        asyncio.run(service.shutdown())


def test_patch_track_supports_validated_automation_merge_and_rejects_bad_lanes(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    service = RenderService(store, tmp_path / "renders")
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "render_service", service)

    proj = Project(title="Track Automation Patch", bpm=120, ppq=480)
    track = proj.add_track(Track(name="Lead Vocal", language="zh"))
    track.automation.energy = [EnvelopePoint(ticks=0, value=0.65)]
    store.save(proj)

    try:
        client = TestClient(server_app.app)
        ok_res = client.patch(
            f"/api/projects/{proj.id}/tracks/{track.id}",
            json={
                "automation": {
                    "air": [
                        {"ticks": 480, "value": 0.85},
                        {"ticks": 0, "value": 0.35},
                    ],
                    "tension": [{"ticks": 240, "value": 0.72}],
                    "pitch_cents": [{"ticks": 120, "value": -45.0}],
                    "volume": [{"ticks": 0, "value": 1.2}],
                    "pan": [{"ticks": 0, "value": -0.25}],
                }
            },
        )
        assert ok_res.status_code == 200, ok_res.text
        body = ok_res.json()["automation"]
        assert [p["ticks"] for p in body["air"]] == [0, 480]
        assert [p["value"] for p in body["air"]] == [0.35, 0.85]
        assert body["tension"][0]["value"] == pytest.approx(0.72)
        assert body["pitch_cents"][0]["value"] == pytest.approx(-45.0)
        assert body["volume"][0]["value"] == pytest.approx(1.2)
        assert body["pan"][0]["value"] == pytest.approx(-0.25)
        # Unpatched lane remains intact.
        assert body["energy"][0]["value"] == pytest.approx(0.65)

        bad_payloads = [
            {"automation": {"unknown_lane": [{"ticks": 0, "value": 0.5}]}},
            {"automation": {"air": [{"ticks": 0, "value": 1.5}]}},
            {"automation": {"pitch_cents": [{"ticks": 0, "value": 900.0}]}},
            {"automation": {"tension": [{"ticks": -10, "value": 0.5}]}},
            {"automation": {"air": [{"ticks": 0, "value": True}]}},
        ]
        for payload in bad_payloads:
            bad = client.patch(f"/api/projects/{proj.id}/tracks/{track.id}", json=payload)
            assert bad.status_code == 422, f"expected 422 for {payload}, got {bad.status_code}"
    finally:
        asyncio.run(service.shutdown())


def test_bootstrap_windows_python_313_profile_guard():
    blocked = bootstrap_models._check_windows_python_profile_compat(
        "full",
        install_deps=True,
        allow_py313=False,
        win=True,
        version_info=(3, 13),
    )
    assert blocked is not None
    assert "3.13" in blocked
    assert "--allow-py313" in blocked
    assert "--profile vocal" in blocked

    assert (
        bootstrap_models._check_windows_python_profile_compat(
            "full",
            install_deps=True,
            allow_py313=True,
            win=True,
            version_info=(3, 13),
        )
        is None
    )
    assert (
        bootstrap_models._check_windows_python_profile_compat(
            "vocal",
            install_deps=True,
            allow_py313=False,
            win=True,
            version_info=(3, 13),
        )
        is None
    )
    assert (
        bootstrap_models._check_windows_python_profile_compat(
            "full",
            install_deps=False,
            allow_py313=False,
            win=True,
            version_info=(3, 13),
        )
        is None
    )
    assert (
        bootstrap_models._check_windows_python_profile_compat(
            "full",
            install_deps=True,
            allow_py313=False,
            win=True,
            version_info=(3, 12),
        )
        is None
    )
    assert (
        bootstrap_models._check_windows_python_profile_compat(
            "full",
            install_deps=True,
            allow_py313=False,
            win=False,
            version_info=(3, 13),
        )
        is None
    )


def test_windows_vc_redist_runtime_diagnostic_and_warning(tmp_path, monkeypatch):
    posix_status = runtime_diagnostics._collect_windows_vc_redist_status(win=False)
    assert posix_status["status"] == "not_applicable"

    fake_win_root = tmp_path / "Windows"
    sys32 = fake_win_root / "System32"
    sys32.mkdir(parents=True)
    missing_status = runtime_diagnostics._collect_windows_vc_redist_status(
        win=True,
        system_root=str(fake_win_root),
    )
    assert missing_status["status"] == "missing"
    assert "vc_redist.x64.exe" in missing_status["install_hint"]

    (sys32 / "vcruntime140.dll").write_bytes(b"dll")
    (sys32 / "vcruntime140_1.dll").write_bytes(b"dll")
    ok_status = runtime_diagnostics._collect_windows_vc_redist_status(
        win=True,
        system_root=str(fake_win_root),
    )
    assert ok_status["status"] == "ok"

    monkeypatch.setattr(
        runtime_diagnostics,
        "_collect_windows_vc_redist_status",
        lambda: missing_status,
    )
    monkeypatch.setattr(
        runtime_diagnostics,
        "_collect_gpu_status",
        lambda: {"status": "ok", "name": "", "detail": "ok"},
    )
    monkeypatch.setattr(
        runtime_diagnostics,
        "_collect_memory_status",
        lambda: {"status": "ok", "pagefile_headroom_gb": 16.0, "detail": "ok"},
    )
    monkeypatch.setattr(
        runtime_diagnostics,
        "_collect_ffmpeg_status",
        lambda: {"status": "ok", "detail": "ok"},
    )
    monkeypatch.setattr(
        runtime_diagnostics,
        "_collect_models_status",
        lambda root, data, cuda_capable=False: [
            {"id": "soulx_singer", "name": "SoulX-Singer", "status": "ready"},
            {"id": "acestep_15", "name": "ACE-Step 1.5", "status": "ready"},
            {"id": "demucs", "name": "Demucs", "status": "ready"},
        ],
    )
    monkeypatch.setattr(
        runtime_diagnostics,
        "_collect_diffsinger_status",
        lambda data, cuda_capable=False: SimpleNamespace().__dict__,
    )
    diag = runtime_diagnostics.collect_runtime_diagnostics(tmp_path, tmp_path / "data")
    assert diag["vc_redist"]["status"] == "missing"
    assert any("Visual C++ Redistributable" in item for item in diag["warnings"])

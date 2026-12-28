from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path

import httpx
import mido
import pytest
from fastapi.testclient import TestClient

from bdf_studio import cli, mcp_server
from bdf_studio.core.freeze import (
    FrozenTrackLockError,
    freeze_context_hash,
    freeze_source_hash,
)
from bdf_studio.core.models import (
    AudioClip,
    EffectInstance,
    EQ3Settings,
    FrozenTrackState,
    Project,
    Track,
    TrackType,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.importers.midi import import_midi
from bdf_studio.server import app as server_app
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent


def _write_tiny_wav(path: Path, duration_samples: int = 96000, sample_rate: int = 48000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * duration_samples)
    return path


def _freeze_track(project: Project, track: Track, wav_path: Path) -> str:
    freeze_clip = AudioClip(
        id=f"frozen_{track.id}",
        path=str(wav_path),
        start_ticks=0,
        duration_ticks=1920,
    )
    track.clips.append(freeze_clip)
    track.frozen = FrozenTrackState(
        audio_path=str(wav_path),
        audio_clip_id=freeze_clip.id,
        sample_rate=48000,
        duration_ticks=1920,
        source_hash=freeze_source_hash(track),
        context_hash=freeze_context_hash(project),
    )
    return freeze_clip.id


def _make_zero_tempo_midi(path: Path) -> Path:
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    track.append(mido.MetaMessage("set_tempo", tempo=0, time=0))
    track.append(mido.Message("note_on", note=60, velocity=96, time=0))
    track.append(mido.Message("note_off", note=60, velocity=0, time=480))
    mid.tracks.append(track)
    mid.save(str(path))
    return path


def _wait_health(base: str) -> None:
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=2.5).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def test_midi_zero_tempo_rejected_with_422_across_endpoints(tmp_path, monkeypatch):
    bad_mid = _make_zero_tempo_midi(tmp_path / "zero_tempo.mid")

    with pytest.raises(ValueError, match="tempo"):
        import_midi(bad_mid)

    store = ProjectStore(tmp_path / "data" / "projects")
    project = Project(title="Zero Tempo Guard", ppq=480)
    project.tracks.append(Track(name="Vocal 1", type=TrackType.VOCAL, language="en"))
    store.save(project)

    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "UPLOADS", tmp_path / "data" / "uploads")
    monkeypatch.setattr(server_app, "publish_project", lambda *_args, **_kwargs: None)

    with TestClient(server_app.app, raise_server_exceptions=False) as client:
        with bad_mid.open("rb") as fh:
            r_project = client.post(
                "/api/import/midi",
                files={"file": ("zero_tempo.mid", fh, "audio/midi")},
            )
        assert r_project.status_code == 422

        with bad_mid.open("rb") as fh:
            r_clips = client.post(
                f"/api/projects/{project.id}/import-midi-clips",
                files={"file": ("zero_tempo.mid", fh, "audio/midi")},
            )
        assert r_clips.status_code == 422

        with bad_mid.open("rb") as fh:
            r_vocal = client.post(
                f"/api/projects/{project.id}/import-vocal-midi",
                files={"file": ("zero_tempo.mid", fh, "audio/midi")},
            )
        assert r_vocal.status_code == 422


def test_mcp_and_cli_frozen_track_audio_ops_reject_without_leaking_wavs(tmp_path, monkeypatch):
    data = tmp_path / "data"
    uploads = data / "uploads"
    store = ProjectStore(data / "projects")
    wav = _write_tiny_wav(uploads / "freeze_source.wav")

    project = Project(title="Frozen Leak Guard", ppq=480)
    frozen_track = Track(name="Frozen Vocal", type=TrackType.VOCAL, language="en")
    project.tracks.append(frozen_track)
    freeze_clip_id = _freeze_track(project, frozen_track, wav)
    store.save(project)

    before_files = sorted(item.name for item in uploads.iterdir())

    monkeypatch.setattr(mcp_server, "DATA", data)
    monkeypatch.setattr(mcp_server, "UPLOADS", uploads)
    monkeypatch.setattr(mcp_server, "store", store)
    monkeypatch.setattr(mcp_server, "notify_media", lambda *_args, **_kwargs: None)

    with pytest.raises(FrozenTrackLockError):
        mcp_server.process_clip(project.id, frozen_track.id, freeze_clip_id, "reverse")
    with pytest.raises(FrozenTrackLockError):
        mcp_server.warp_clip(project.id, frozen_track.id, freeze_clip_id, enabled=True)
    with pytest.raises(FrozenTrackLockError):
        mcp_server.consolidate_clips(project.id, frozen_track.id, [freeze_clip_id])

    assert sorted(item.name for item in uploads.iterdir()) == before_files

    monkeypatch.setattr(cli, "DATA", data)
    monkeypatch.setattr(cli, "notify_media", lambda *_args, **_kwargs: None)

    for argv in (
        ["process-clip", project.id, frozen_track.id, freeze_clip_id, "reverse"],
        ["warp-clip", project.id, frozen_track.id, freeze_clip_id, "--enabled"],
        ["consolidate-clips", project.id, frozen_track.id, freeze_clip_id],
    ):
        if argv[0] == "process-clip":
            ns = argparse.Namespace(
                project=project.id,
                track=frozen_track.id,
                clip=freeze_clip_id,
                operation="reverse",
                pitch_semitones=0.0,
                formant_semitones=0.0,
                tempo_factor=None,
            )
            with pytest.raises(FrozenTrackLockError):
                cli.cmd_process_clip(ns)
        elif argv[0] == "warp-clip":
            ns = argparse.Namespace(
                project=project.id,
                track=frozen_track.id,
                clip=freeze_clip_id,
                reset=False,
                sync_project=False,
                mode=None,
                set_clip_start=None,
                slide=None,
                markers_json=None,
                enabled=True,
                disabled=False,
            )
            with pytest.raises(FrozenTrackLockError):
                cli.cmd_warp_clip(ns)
        else:
            ns = argparse.Namespace(
                project=project.id,
                track=frozen_track.id,
                clip_ids=freeze_clip_id,
            )
            with pytest.raises(FrozenTrackLockError):
                cli.cmd_consolidate_clips(ns)

    assert sorted(item.name for item in uploads.iterdir()) == before_files


def test_external_plugin_effect_endpoint_rejects_frozen_track_before_inspection(tmp_path, monkeypatch):
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    wav = _write_tiny_wav(tmp_path / "frozen.wav")
    project = Project(title="Plugin Frozen Guard", ppq=480)
    track = Track(name="Frozen Lead", type=TrackType.VOCAL, language="en")
    project.tracks.append(track)
    _freeze_track(project, track, wav)
    store.save(project)

    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "publish_project", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("BDF_STUDIO_ALLOW_REMOTE_PLUGINS", "1")

    with TestClient(server_app.app, raise_server_exceptions=False) as client:
        resp = client.post(
            f"/api/projects/{project.id}/external-plugin-effects",
            json={
                "path": str(tmp_path / "nonexistent.vst3"),
                "owner": "track",
                "owner_id": track.id,
            },
        )
        assert resp.status_code == 422
        assert "frozen" in resp.json().get("detail", "").lower()


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_round17_daw_select_subwindow_and_frozen_mixer_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or "") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    wav = _write_tiny_wav(data / "uploads" / "frozen_mixer.wav")

    project_a = Project(title="Round 17 Project A", ppq=480)
    frozen_track = Track(
        name="Track A Frozen",
        type=TrackType.VOCAL,
        language="en",
        effects=[EffectInstance(type="eq3", eq3=EQ3Settings())],
    )
    project_a.tracks.append(frozen_track)
    _freeze_track(project_a, frozen_track, wav)
    store.save(project_a)

    project_b = Project(title="Round 17 Project B", ppq=480)
    project_b.tracks.append(Track(name="Track B Beta", type=TrackType.VOCAL, language="en"))
    store.save(project_b)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    from bdf_studio.core.platform_utils import subprocess_no_window_kwargs

    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **subprocess_no_window_kwargs(),
    )
    base = f"http://127.0.0.1:{port}"
    errors: list[str] = []
    try:
        _wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                # 1. Mixer FX lock + DawSelect focus/Tab/clamp on main workstation
                ctx = browser.new_context(viewport={"width": 1280, "height": 820})
                page = ctx.new_page()
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                page.add_init_script(
                    f"localStorage.setItem('bdf_studio_ui_locale', 'en'); localStorage.setItem('bdf_studio_current_project_id', '{project_a.id}');"
                )
                page.goto(f"{base}/?round17-qa=1&lang=en", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=8000)

                page.get_by_label("Toggle mixer", exact=True).click()
                page.wait_for_selector(".mixer-panel", timeout=4000)
                page.locator(f'.mixer-strip[data-track-id="{frozen_track.id}"] button.fx-btn').click()
                page.wait_for_selector(".mixer-fx-drawer .fx-locked-notice", timeout=4000)
                assert "frozen" in page.locator(".mixer-fx-drawer .fx-locked-notice").inner_text().lower()
                assert page.locator(".mixer-fx-drawer .fx-editor-body.is-locked").count() == 1
                assert page.get_by_label("Open FX library", exact=True).is_disabled()
                assert page.get_by_title("Insert Vocal EQ", exact=True).is_disabled()
                page.get_by_label("Close FX panel", exact=True).click()

                # DawSelect inside Voice Library popover: click opens, option click preserves focus on <select>, Tab closes menu
                page.locator(".rail-global-toggles .voice-library-toggle, .v2-rail-head .voice-library-toggle").first.click()
                page.wait_for_selector(".voice-library-popover", timeout=4000)
                select_wrap = page.locator(".voice-library-controls .bdf-select").first
                select_native = select_wrap.locator("select.bdf-select-native")
                select_native.click()
                page.wait_for_selector(".bdf-select-menu", timeout=3000)
                menu_box = page.locator(".bdf-select-menu").bounding_box()
                assert menu_box is not None
                assert menu_box["x"] >= 0 and menu_box["x"] + menu_box["width"] <= 1280
                page.locator(".bdf-select-menu .bdf-select-option").nth(1).click()
                page.wait_for_function("document.querySelectorAll('.bdf-select-menu').length === 0", timeout=3000)
                focused = page.evaluate(
                    "() => Boolean(document.activeElement && document.activeElement.classList.contains('bdf-select-native'))"
                )
                assert focused, "DawSelect mouse click dropped focus to document.body"

                select_native.press(" ")
                page.wait_for_selector(".bdf-select-menu", timeout=3000)
                page.keyboard.press("Tab")
                page.wait_for_function("document.querySelectorAll('.bdf-select-menu').length === 0", timeout=3000)
                page.keyboard.press("Escape")
                ctx.close()

                # 2. SubWindowApp (?desktop=1) honors stale localStorage on cold-start,
                #    but explicit project_switch overrides remembered project ID.
                sub_ctx = browser.new_context(viewport={"width": 980, "height": 580})
                sub_ctx.add_init_script(
                    f"localStorage.setItem('bdf_studio_ui_locale', 'en'); localStorage.setItem('bdf_studio_current_project_id', '{project_a.id}');"
                )
                sub_page = sub_ctx.new_page()
                sub_page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                sub_page.goto(f"{base}/?desktop=1&window=mixer&project={project_b.id}", wait_until="networkidle")
                sub_page.wait_for_selector(".bdf-subwindow-mixer .mixer-panel.is-subwindow", timeout=8000)
                assert "Track A Frozen" in sub_page.locator(".bdf-subwindow-mixer").inner_text()

                sub_page.evaluate(
                    """([targetId]) => {
                      const channel = new BroadcastChannel('bdf-studio-sync')
                      channel.postMessage({ type: 'project_switch', projectId: targetId })
                      channel.close()
                    }""",
                    [project_b.id],
                )
                sub_page.wait_for_function(
                    "() => (document.querySelector('.bdf-subwindow-mixer')?.textContent || '').includes('Track B Beta')",
                    timeout=5000,
                )
                sub_ctx.close()

                assert not errors, f"Browser console errors recorded: {errors}"
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except Exception:
            server.kill()

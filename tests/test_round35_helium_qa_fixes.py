from __future__ import annotations

import math
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from pydantic import ValidationError

from bdf_studio.core import audio_editing
from bdf_studio.core.models import (
    AudioClip,
    Note,
    Phoneme,
    Project,
    TempoPoint,
    TimedLyric,
    Track,
    TrackType,
    WarpMarker,
)
from bdf_studio.core.phonemes import PhonemeError, validate_phoneme_timing
from bdf_studio.engines import acemusic_flash, acestep_worker, processes, soulx_worker
from bdf_studio.exporters.ustx import _ms_offset_to_ustx_ticks
from bdf_studio.server.app import app


def test_ustx_exporter_ms_offset_negative_under_tempo_change():
    proj = Project(bpm=60.0, ppq=480, tempo_map=[TempoPoint(ticks=0, bpm=60.0), TempoPoint(ticks=10, bpm=240.0)])
    assert _ms_offset_to_ustx_ticks(proj, 0, -80.0, 1.0) == proj.seconds_to_ticks_from(0, -0.080)
    assert _ms_offset_to_ustx_ticks(proj, 0, -80.0, 1.0) == -38


def test_phoneme_note_timed_lyric_finiteness_and_timing_validation():
    with pytest.raises(ValidationError):
        Phoneme(symbol="a", start_ms=float("nan"), duration_ms=10.0)
    with pytest.raises(ValidationError):
        Phoneme(symbol="a", start_ms=0.0, duration_ms=float("inf"))
    with pytest.raises(ValidationError):
        Note(start_ticks=0, duration_ticks=480, pitch=60, pitch_modulation=float("nan"))
    with pytest.raises(ValidationError):
        TimedLyric(text="hi", start=float("inf"), end=1.0)
    with pytest.raises(ValidationError):
        TimedLyric(text="hi", start=0.0, end=float("inf"))
    with pytest.raises(PhonemeError, match="finite and positive"):
        validate_phoneme_timing([Phoneme(symbol="aa", start_ms=0.0, duration_ms=-10.0, is_vowel=True)], require_beat_anchor=True)


def test_request_validation_error_sanitizes_non_finite_floats_to_422():
    client = TestClient(app)
    created = client.post("/api/projects", json={"title": "SanitizeValidation"}).json()
    pid = created["id"]
    try:
        r_bus = client.post(
            f"/api/projects/{pid}/buses",
            content='{"name": "b2", "volume": NaN}',
            headers={"content-type": "application/json"},
        )
        assert r_bus.status_code == 422
        r_room = client.post(
            f"/api/projects/{pid}/room-size",
            content='{"room_size": NaN}',
            headers={"content-type": "application/json"},
        )
        assert r_room.status_code == 422
    finally:
        client.delete(f"/api/projects/{pid}")


def test_sibling_warp_helpers_rollback_on_failure(tmp_path: Path):
    src = tmp_path / "src.wav"
    sr = 16000
    sf.write(str(src), np.sin(2 * np.pi * 220.0 * np.arange(sr) / sr).astype(np.float32), sr)
    clip = AudioClip(
        path=str(src),
        start_ticks=0,
        duration_ticks=960,
        offset_ticks=0,
        warp_active=True,
        warp_slide_seconds=0.1,
        warp_slide_ticks=96.0,
        warp_markers=[WarpMarker(source_seconds=0.0, target_seconds=0.0), WarpMarker(source_seconds=1.0, target_seconds=1.0)],
        warp_source={"path": str(src), "offset_ticks": 0, "duration_ticks": 960, "source_offset_seconds": 0.0, "visible_seconds": 1.0},
    )
    proj = Project(title="WarpRollback", ppq=480, bpm=120, tracks=[Track(name="A", type=TrackType.AUDIO, clips=[clip])])
    uploads = tmp_path / "uploads"
    uploads.mkdir()

    with patch.object(audio_editing, "update_clip_warp_markers", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError, match="boom"):
            audio_editing.slide_clip_warp(proj, clip, 0.25, uploads)
    assert math.isclose(clip.warp_slide_seconds, 0.1)
    assert clip.processing_history == []

    with patch.object(audio_editing, "update_clip_warp_markers", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError, match="boom"):
            audio_editing.set_clip_start_at_warp_position(proj, clip, 0.5, uploads)
    assert math.isclose(clip.warp_slide_seconds, 0.1)
    assert clip.warp_source["offset_ticks"] == 0
    assert clip.processing_history == []

    clip_off = clip.model_copy(deep=True)
    clip_off.warp_active = False
    clip_off.offset_ticks = 120
    with pytest.raises(ValueError, match="trim changed"):
        audio_editing.set_clip_warp_enabled(proj, clip_off, True, uploads)
    assert math.isclose(clip_off.warp_slide_seconds, 0.1)


def test_timeout_validation_and_acestep_verbatim_stripping(tmp_path: Path):
    with patch.object(processes.subprocess, "Popen") as spy_popen:
        for bad in (0, -1, float("nan"), float("inf")):
            with pytest.raises(ValueError, match="finite positive"):
                processes.run_cancellable([sys.executable, "-c", "pass"], timeout=bad)
        spy_popen.assert_not_called()

    soulx_mgr = soulx_worker.SoulXWorkerManager(tmp_path)
    with patch.object(soulx_mgr, "_spawn_locked") as spy_spawn:
        for bad in (0, float("nan"), float("inf")):
            with pytest.raises(ValueError, match="finite positive"):
                soulx_mgr.request({"op": "ping"}, timeout_s=bad)
        spy_spawn.assert_not_called()

    ace_mgr = acestep_worker.AceStepWorkerManager(tmp_path)
    with patch.object(ace_mgr, "_spawn_locked") as spy_spawn:
        for bad in (0, float("nan"), float("inf")):
            with pytest.raises(ValueError, match="finite positive"):
                ace_mgr.request({"op": "ping"}, timeout_s=bad)
        spy_spawn.assert_not_called()

    ace_src = Path(acestep_worker.__file__).read_text(encoding="utf-8")
    assert "strip_windows_verbatim_prefix" in ace_src

    client = acemusic_flash.AceMusicFlashClient("http://127.0.0.1:23765")
    with patch.object(client, "control_session") as spy_ctrl:
        with pytest.raises(acemusic_flash.FlashRequestError, match="timeout_s"):
            client.wait_and_download("sess1", tmp_path / "x.wav", timeout_s=float("nan"))
        with pytest.raises(acemusic_flash.FlashRequestError, match="poll_interval_s"):
            client.wait_and_download("sess1", tmp_path / "x.wav", timeout_s=5.0, poll_interval_s=-1.0)
        spy_ctrl.assert_not_called()

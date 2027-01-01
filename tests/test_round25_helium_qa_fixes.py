"""Regression tests for Wave 25 Helium QA backend, engine, and Tauri fixes."""
from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path

from bdf_studio.core.models import Note, PitchPoint, Project, Track, TrackType
from bdf_studio.core.project_locks import async_project_mutation_lock
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines.diffsinger_phonemes import resolve_note_diffsinger_phonemes
from bdf_studio.engines.soulx import _mixed_cantonese_english_tokens, _mixed_mandarin_english_tokens
from bdf_studio.exporters.master import export_master_wav
from bdf_studio.exporters.ufdata import export_ufdata
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.importers.ufdata import import_ufdata
from bdf_studio.importers.ustx import import_ustx
from bdf_studio.server.render_service import RenderService

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_w25_d5_01_10_render_service_recovery_and_uuid_cache():
    rec_src = inspect.getsource(RenderService.recovery_coro)
    assert "_recover_and_run_music_generation" in rec_src
    drain_src = inspect.getsource(RenderService._drain_job_queue)
    assert "already_terminal = job.status in _TERMINAL_JOB_STATUSES" in drain_src
    assert "self._record_job_exception(job, exc)" in drain_src
    cache_src = inspect.getsource(RenderService._render_vocal_clip_cached)
    assert "uuid.uuid4().hex[:8]" in cache_src


def test_w25_d5_02_async_project_mutation_lock_cancellation_handshake(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    src = inspect.getsource(async_project_mutation_lock)
    assert "handshake_lock = threading.Lock()" in src
    assert "should_release = cancelled" in src
    assert "file_cm.__exit__(None, None, None)" in src

    async def _roundtrip() -> None:
        async with async_project_mutation_lock(store, "proj_test"):
            pass

    asyncio.run(_roundtrip())


def test_w25_d5_03_export_master_wav_stages_atomically(tmp_path, monkeypatch):
    import numpy as np
    import pytest

    src = inspect.getsource(export_master_wav)
    assert "TemporaryDirectory(" in src
    assert "atomic_replace(staged, output_path)" in src

    project = Project(title="Master Atomic", bpm=120)
    output_path = tmp_path / "master.wav"
    dummy_samples = np.zeros((480, 2), dtype=np.float32)

    # 1. Unity master_volume calls write_standards_compliant_master directly
    # without double-staging, preserving sample-capture monkeypatch compatibility.
    captured = {}

    def _capture_only(samples, path, sr):
        captured["path"] = path
        return path

    monkeypatch.setattr("bdf_studio.exporters.master._project_master_mix", lambda _p, _sr: dummy_samples)
    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", _capture_only)
    export_master_wav(project, output_path, sample_rate=48000)
    assert captured["path"] == output_path

    # 2. Non-unity master_volume stages atomically so a mid-write failure leaves
    # any existing output_path completely intact.
    output_path.write_bytes(b"ORIGINAL-MASTER-BYTES")
    project.metadata["master_volume"] = 0.5

    def _write_staged(samples, path, sr):
        Path(path).write_bytes(b"STAGED")
        return path

    def _fail_write_wav(*args, **kwargs):
        raise RuntimeError("simulated disk write failure")

    monkeypatch.setattr("bdf_studio.exporters.master.write_standards_compliant_master", _write_staged)
    monkeypatch.setattr("bdf_studio.exporters.master.read_audio", lambda _p: (dummy_samples, 48000))
    monkeypatch.setattr("bdf_studio.exporters.master.write_wav", _fail_write_wav)
    with pytest.raises(RuntimeError, match="simulated disk write failure"):
        export_master_wav(project, output_path, sample_rate=48000)
    assert output_path.read_bytes() == b"ORIGINAL-MASTER-BYTES"


def test_w25_d5_04_ustx_preserves_pitch_point_at_minus_40ms(tmp_path):
    project = Project(title="USTX -40ms", bpm=120)
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    note = Note(
        start_ticks=480,
        duration_ticks=480,
        pitch=60,
        lyric="啊",
        pitch_snap_first=True,
        pitch_curve=[PitchPoint(offset_ms=-40.0, cents=150.0, shape="io")],
    )
    track.notes.append(note)
    out = tmp_path / "pitch40.ustx"
    export_ustx(project, out)
    imported = import_ustx(out)
    pts = imported.tracks[0].notes[0].pitch_curve
    assert any(abs(p.offset_ms - (-40.0)) < 0.05 and abs(p.cents - 150.0) < 1.0 for p in pts), pts


def test_w25_d5_05_ufdata_clamps_minimum_note_duration(tmp_path):
    project = Project(title="UFDATA PPQ960", ppq=960, bpm=120)
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh"))
    track.notes.append(Note(start_ticks=0, duration_ticks=1, pitch=60, lyric="啊"))
    out = tmp_path / "tiny.ufdata"
    export_ufdata(project, out)
    raw = json.loads(out.read_text(encoding="utf-8"))
    note = raw["project"]["tracks"][0]["notes"][0]
    assert note["tickOff"] > note["tickOn"]
    imported = import_ufdata(out)
    assert len(imported.tracks[0].notes) == 1


def test_w25_d5_06_07_08_09_server_mcp_store_and_video_safety():
    app_src = (REPO_ROOT / "bdf_studio" / "server" / "app.py").read_text(encoding="utf-8")
    assert "target.unlink(missing_ok=True)" in app_src
    assert "entries: list[tuple[float, Path]] = []" in app_src

    mcp_src = (REPO_ROOT / "bdf_studio" / "mcp_server.py").read_text(encoding="utf-8")
    assert "with render_handoff_state_lock:\n                render_handoff_mirrors[result.id]" in mcp_src

    store_src = (REPO_ROOT / "bdf_studio" / "core" / "project_store.py").read_text(encoding="utf-8")
    assert 'for path in self.root.glob("*.bdfproj"):' in store_src

    video_src = (REPO_ROOT / "bdf_studio" / "exporters" / "video.py").read_text(encoding="utf-8")
    assert "def _parse_duration(" in video_src
    assert '"N/A"' in video_src


def test_w25_d6_01_diffsinger_mixed_mode_polyphone_disambiguation():
    class _FakeResources:
        entries_by_lang = {
            "zh": {
                "yin": ["zh/i", "zh/in"],
                "yue": ["zh/ve"],
                "le": ["zh/l", "zh/e"],
            }
        }

        def ensure_language_loaded(self, _lang: str) -> None:
            return None

        def normalize_symbol(self, sym: str, _lang: str) -> str:
            return sym

    note = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="音乐")
    phones, is_rest = resolve_note_diffsinger_phonemes(note, "mixed", _FakeResources())
    assert not is_rest
    assert phones == ["zh/i", "zh/in", "zh/ve"], phones


def test_w25_d6_02_soulx_mixed_modes_accept_smart_and_multi_apostrophes():
    phoneset = {
        "zh_ni3",
        "zh_hao3",
        "yue_nei5",
        "yue_hou2",
        "en_AY1",
        "en_M",
        "en_R",
        "en_AA1",
        "en_K",
        "en_AH0",
        "en_N",
        "en_OW1",
        "en_L",
    }
    zh_tokens = _mixed_mandarin_english_tokens("I\u2019m 你好", phoneset)
    assert zh_tokens == ["en_AY1-M", "zh_ni3", "zh_hao3"]
    zh_multi = _mixed_mandarin_english_tokens("rock'n'roll 你好", phoneset)
    assert zh_multi == ["en_R-AA1-K-AH0-N-R-OW1-L", "zh_ni3", "zh_hao3"]
    yue_tokens = _mixed_cantonese_english_tokens("I\u2019m 你好", phoneset)
    assert yue_tokens == ["en_AY1-M", "yue_nei5", "yue_hou2"]
    yue_multi = _mixed_cantonese_english_tokens("rock'n'roll 你好", phoneset)
    assert yue_multi == ["en_R-AA1-K-AH0-N-R-OW1-L", "yue_nei5", "yue_hou2"]


def test_w25_d6_03_04_tauri_subwindow_recovery_and_diffsinger_precision_override():
    lib_rs = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "fn reset_close_states_on_sidecar_crash(" in lib_rs
    assert "map.retain(|k, _| !k.starts_with(\"sub_\"));" in lib_rs
    assert "fn should_navigate_existing_subwindow(" in lib_rs
    assert "port_changed || (project_changed && !subwindow_dirty)" in lib_rs
    assert "existing_url.as_ref().and_then(|u| u.port()) != Some(port)" in lib_rs

    ds_src = (REPO_ROOT / "bdf_studio" / "engines" / "diffsinger.py").read_text(encoding="utf-8")
    assert ds_src.count("if precision_override is None:") >= 2

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core import phonemes as phoneme_core
from bdf_studio.core import platform_utils
from bdf_studio.core import runtime_diagnostics as diag
from bdf_studio.core.models import Note, Project, Track, TrackType, VocalClip
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines.diffsinger import DiffSingerEngine, DiffSingerLibrary
from bdf_studio.engines.soulx import (
    SoulXSingerEngine,
    build_soulx_target_metadata,
    prepare_normalized_reference,
)
from bdf_studio.server import app as server_app
from bdf_studio.server.render_service import RenderService


def _minimal_phoneset(path: Path, extra: list[str] | None = None) -> Path:
    tokens = [
        "<SP>",
        "zh_ni3",
        "zh_hao3",
        "zh_la1",
        "zh_en2",
        "zh_en5",
        "en_L",
        "en_AE0",
        "en_AA0",
        "en_HH",
        "en_AH0",
        "en_M",
        "en_UW0",
        "en_IY0",
    ]
    if extra:
        tokens.extend(extra)
    path.write_text(json.dumps(tokens), encoding="utf-8")
    return path


def test_merge_unacknowledged_render_outputs_preserves_vocal_mode_and_clip_renders():
    clip_a = VocalClip(
        id="vc_1",
        name="Verse",
        start_ticks=0,
        duration_ticks=960,
        render_path="renders/proj_1/vocal_clip_cache/vc_1.wav",
        render_revision=2,
        render_fingerprint="fp_vc_1",
        render_preroll_seconds=0.1,
    )
    current = Project(
        id="proj_1",
        title="Test",
        tracks=[
            Track(
                id="track_v",
                name="Vocal",
                type=TrackType.VOCAL,
                vocal_render_mode="clip_local",
                render_path="renders/proj_1/job_1/vocal.wav",
                render_revision=3,
                render_fingerprint="fp_track",
                vocal_clips=[clip_a],
            )
        ],
    )
    stale_incoming = Project(
        id="proj_1",
        title="Test",
        tracks=[
            Track(
                id="track_v",
                name="Vocal",
                type=TrackType.VOCAL,
                vocal_render_mode="whole_track",
                render_path=None,
                render_revision=0,
                render_fingerprint=None,
                vocal_clips=[
                    VocalClip(
                        id="vc_1",
                        name="Verse",
                        start_ticks=0,
                        duration_ticks=960,
                        render_path=None,
                        render_revision=0,
                        render_fingerprint=None,
                    )
                ],
            )
        ],
    )
    merged = server_app.merge_unacknowledged_render_outputs(current, stale_incoming)
    merged_track = merged.tracks[0]
    assert merged_track.vocal_render_mode == "clip_local"
    assert merged_track.render_path == "renders/proj_1/job_1/vocal.wav"
    assert merged_track.vocal_clips[0].render_path == "renders/proj_1/vocal_clip_cache/vc_1.wav"
    assert merged_track.vocal_clips[0].render_revision == 2
    assert merged_track.vocal_clips[0].render_fingerprint == "fp_vc_1"
    assert merged_track.vocal_clips[0].render_preroll_seconds == pytest.approx(0.1)


def test_split_and_melisma_endpoints_include_updated_project(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient

    data_dir = tmp_path / "data"
    store = ProjectStore(data_dir / "projects")
    service = RenderService(store, data_dir / "renders")
    monkeypatch.setattr(server_app, "DATA", data_dir)
    monkeypatch.setattr(server_app, "store", store)
    monkeypatch.setattr(server_app, "render_service", service)

    project = store.create("Split Snapshot Sync")
    track = Track(
        name="Lead",
        type=TrackType.VOCAL,
        language="zh",
        notes=[Note(id="n1", start_ticks=0, duration_ticks=960, pitch=60, lyric="你")],
    )
    project.add_track(track)
    store.save(project)

    client = TestClient(server_app.app)
    split_resp = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes/n1/split",
        json={"split_ticks": 480},
    )
    assert split_resp.status_code == 200, split_resp.text
    split_body = split_resp.json()
    assert "project" in split_body
    updated_track = next(t for t in split_body["project"]["tracks"] if t["id"] == track.id)
    assert len(updated_track["notes"]) == 2
    first_id = split_body["first"]["id"]

    melisma_resp = client.post(
        f"/api/projects/{project.id}/tracks/{track.id}/notes/{first_id}/melisma",
        json={"start_ticks": 120, "duration_ticks": 240, "pitch": 62},
    )
    assert melisma_resp.status_code == 200, melisma_resp.text
    melisma_body = melisma_resp.json()
    assert "project" in melisma_body
    assert melisma_body["melisma"]["lyric"] == "-"


def test_soulx_handles_blank_rest_notes_nasal_interjections_and_english_fallback(tmp_path: Path):
    phoneset_path = _minimal_phoneset(tmp_path / "phone_set.json")
    project = Project(bpm=120)
    track = Track(
        name="Lead",
        type=TrackType.VOCAL,
        language="mixed",
        notes=[
            Note(start_ticks=0, duration_ticks=480, pitch=60, lyric=""),
            Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="嗯"),
            Note(start_ticks=960, duration_ticks=480, pitch=64, lyric="_"),
            Note(start_ticks=1440, duration_ticks=480, pitch=65, lyric="lah"),
            Note(start_ticks=1920, duration_ticks=480, pitch=67, lyric="hmm"),
        ],
    )
    project.add_track(track)

    phoneme_core.ensure_ordered_note_phonemes(
        track.notes,
        "mixed",
        lambda n: project.tick_duration_seconds(n.start_ticks, n.duration_ticks) * 1000.0,
    )
    meta = build_soulx_target_metadata(project, track, phoneset_path)[0]
    tokens = meta["phoneme"].split()
    assert "zh_en2" in tokens or "zh_en5" in tokens
    assert any(tok.startswith("en_") for tok in tokens)
    assert "<SP>" in tokens

    all_blank = Track(
        name="Blank",
        type=TrackType.VOCAL,
        language="zh",
        notes=[
            Note(start_ticks=0, duration_ticks=480, pitch=60, lyric=""),
            Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="_"),
        ],
    )
    with pytest.raises(ValueError, match="no singable lyrics"):
        build_soulx_target_metadata(Project(bpm=120, tracks=[all_blank]), all_blank, phoneset_path)


def test_prepare_normalized_reference_transcodes_non_wav_and_handles_missing_reference(tmp_path: Path):
    cache_root = tmp_path / "cache"
    flac_path = tmp_path / "prompt.flac"
    sr = 24000
    t = np.arange(sr // 2, dtype=np.float32) / float(sr)
    audio = (0.18 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
    sf.write(str(flac_path), audio, sr, format="FLAC")

    out = prepare_normalized_reference(flac_path, cache_root=cache_root)
    assert out != flac_path
    assert out.suffix == ".wav"
    assert out.exists()

    # Stale nonexistent reference_voice_path on track falls back cleanly to premade demo voice
    missing_track = Track(
        name="Lead",
        type=TrackType.VOCAL,
        language="zh",
        voice_id="zero-shot-reference",
        reference_voice_path=str(tmp_path / "does_not_exist.wav"),
        notes=[Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你")],
    )
    resolved = RenderService._resolve_single_vocal_reference(missing_track)
    assert resolved.reference_voice_path
    assert Path(resolved.reference_voice_path).exists()

    custom_track = Track(
        name="Harmony",
        type=TrackType.VOCAL,
        language="zh",
        voice_id="custom-voice-b",
        reference_voice_path=str(tmp_path / "missing_custom.wav"),
        notes=[Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="啊")],
    )
    resolved_custom = RenderService._resolve_single_vocal_reference(custom_track)
    assert resolved_custom.voice_id == "custom-voice-b"


def test_cpu_only_host_auto_routes_to_diffsinger_when_soulx_requires_cuda(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "0")
    vb = tmp_path / "diffsinger" / "voicebanks" / "TestBank"
    voc = vb / "vocoder"
    voc.mkdir(parents=True)
    (vb / "dsconfig.yaml").write_text("acoustic: acoustic.onnx\nphonemes: phonemes.json\nvocoder: vocoder\n", encoding="utf-8")
    (vb / "phonemes.json").write_text('{"SP": 0, "a": 1}', encoding="utf-8")
    (vb / "acoustic.onnx").write_bytes(b"onnx")
    (voc / "vocoder.yaml").write_text("name: voc\nmodel: model.onnx\nsample_rate: 44100\nhop_size: 512\n", encoding="utf-8")
    (voc / "model.onnx").write_bytes(b"voc")

    fake_soulx_repo = tmp_path / "external" / "SoulX-Singer"
    (fake_soulx_repo / "cli").mkdir(parents=True)
    (fake_soulx_repo / "cli" / "inference.py").write_text("# stub\n", encoding="utf-8")
    (fake_soulx_repo / "pretrained_models" / "SoulX-Singer").mkdir(parents=True)
    (fake_soulx_repo / "pretrained_models" / "SoulX-Singer" / "model.pt").write_bytes(b"pt")

    store = ProjectStore(tmp_path / "projects")
    proj = store.create("CPUFallback")
    proj.tracks.append(
        Track(
            name="Lead",
            type=TrackType.VOCAL,
            language="zh",
            vocal_engine="auto",
            notes=[Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="啊")],
        )
    )
    svc = RenderService(store, tmp_path / "renders")
    svc.vocal_engine = SoulXSingerEngine(repo_path=fake_soulx_repo, device="cuda")
    svc.diffsinger_engine = DiffSingerEngine(
        DiffSingerLibrary(voicebanks_dir=vb.parent, vocoders_dir=tmp_path / "diffsinger" / "vocoders"),
        data_dir=tmp_path,
        force_cpu=True,
    )
    monkeypatch.setattr("bdf_studio.server.render_service._probe_cuda_sm_major", lambda _dev: (False, None))

    assert svc.vocal_engine.availability_error() is None
    assert svc._resolve_track_vocal_engine(proj.tracks[0]) == ("diffsinger", None)


def test_windows_runtime_paths_and_diagnostics_faster_whisper_fallback(tmp_path: Path, monkeypatch):
    with patch.object(platform_utils, "is_windows", return_value=True):
        env = platform_utils.utf8_subprocess_env(
            {
                "BDF_STUDIO_DATA_DIR": str(tmp_path / "data"),
                "PYTHONPATH": r"\\?\C:\bdf\site-packages",
                "TMP": r"\\?\C:\Temp",
            }
        )
        assert env["PYTHONPATH"] == r"C:\bdf\site-packages"
        assert env["TMP"] == r"C:\Temp"
        assert Path(env["BDF_STUDIO_DATA_DIR"]).is_absolute()

    # Relative BDF_STUDIO_DATA_DIR is normalized to absolute path
    rel_env = platform_utils.utf8_subprocess_env({"BDF_STUDIO_DATA_DIR": "."})
    assert Path(rel_env["BDF_STUDIO_DATA_DIR"]).is_absolute()

    # On Windows, faster_whisper satisfies soulx_preprocess ASR dependency when nemo is absent
    data = tmp_path / "diag_data"
    soulx = tmp_path / "diag_root" / "external" / "SoulX-Singer"
    (soulx / "cli").mkdir(parents=True)
    (soulx / "cli" / "inference.py").write_text("# stub\n", encoding="utf-8")
    (soulx / "pretrained_models" / "SoulX-Singer").mkdir(parents=True)
    (soulx / "pretrained_models" / "SoulX-Singer" / "model.pt").write_bytes(b"pt")
    (soulx / "pretrained_models" / "SoulX-Singer" / "model-svc.pt").write_bytes(b"pt")
    (soulx / "pretrained_models" / "SoulX-Singer-Preprocess").mkdir(parents=True)
    (soulx / "pretrained_models" / "SoulX-Singer-Preprocess" / "cfg.yaml").write_text("ok: 1\n", encoding="utf-8")
    monkeypatch.setattr(diag, "is_windows", lambda: True)
    monkeypatch.setattr(diag.importlib.util, "find_spec", lambda name: None if name == "nemo" else object())
    models = {m["id"]: m for m in diag._collect_models_status(tmp_path / "diag_root", data, cuda_capable=False)}
    assert models["soulx_preprocess"]["status"] == "ready"
    assert models["soulx_preprocess"]["missing"] == []


def test_soulx_worker_fp32_rejects_silent_output(tmp_path: Path, monkeypatch):
    from bdf_studio.engines import soulx_worker

    save_dir = tmp_path / "out"
    save_dir.mkdir(parents=True)

    def _fake_ensure(*_args, **_kwargs):
        class _Mod:
            @staticmethod
            def process(_args, _cfg, _model):
                sf.write(str(save_dir / "generated.wav"), np.zeros(2400, dtype=np.float32), 24000)

        return _Mod(), {}, object(), False, "fp32", False, 1.0

    monkeypatch.setattr(soulx_worker, "_ensure_real_model", _fake_ensure)
    payload = {
        "op": "render_score",
        "repo": str(tmp_path),
        "model_path": str(tmp_path / "model.pt"),
        "prompt_wav_path": str(tmp_path / "p.wav"),
        "prompt_metadata_path": str(tmp_path / "p.json"),
        "target_metadata_path": str(tmp_path / "t.json"),
        "save_dir": str(save_dir),
        "device": "cpu",
    }
    with pytest.raises(RuntimeError, match="silent vocal output"):
        soulx_worker._run_real_op(payload, {})

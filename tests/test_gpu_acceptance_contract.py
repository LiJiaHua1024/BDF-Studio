import os
from pathlib import Path

import pytest


def test_gpu_acceptance_exercises_bdf_studio_soulx_adapter_not_upstream_example_only():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "SoulXSingerEngine(device=\"cuda\").render_score" in source
    assert "BDF Studio local GPU acceptance" in source
    assert '(60, "你")' in source
    assert '(62, "好")' in source
    assert '(60, "歌")' in source
    assert "--target_metadata_path" not in source
    assert '"--control",' not in source
    assert "preprocessing cache integration" in source
    assert "ACEStepEngine(device=\"auto\").vocal_to_bgm" in source
    assert "ace_verify.toml" not in source
    assert '"task_type": "complete"' in source
    assert 'duration=vocal_info.frames / float(vocal_info.samplerate)' in source


def test_gpu_acceptance_prefers_nvml_before_torch_cuda_fallback():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    nvml = source.index("query_cuda_visible_nvidia_gpu(0)")
    torch_fallback = source.index("import torch")
    assert nvml < torch_fallback
    assert "may create a CUDA" in source


def test_gpu_acceptance_samples_stage_memory_without_parent_cuda():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "class NvidiaMemoryTelemetry" in source
    assert "query_cuda_visible_nvidia_gpu(self.index)" in source
    assert '"max_used_gb"' in source
    assert '"min_free_gb"' in source
    assert "svs_telemetry.start()" in source
    assert "ace_telemetry.start()" in source
    assert "demucs_telemetry.start()" in source
    assert '"memory": svs_memory' in source
    assert '"memory": ace_memory' in source
    assert '"memory": demucs_memory' in source
    assert "torch.cuda.empty_cache" not in source


def test_gpu_acceptance_exercises_production_svc_adapter():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "SoulXSingerEngine(device=\"cuda\").convert_voice" in source
    assert '"soulx_svc_real_render"' in source
    assert '"soulx_svc": svc_out' in source
    assert "svc_telemetry.start()" in source
    assert '"memory": svc_memory' in source


def test_gpu_acceptance_exercises_production_repaint_adapter():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "ACEStepEngine(device=\"auto\").repaint" in source
    assert '"acestep_repaint_real_render"' in source
    assert '"task_type": "repaint"' in source
    assert '"acestep_repaint": repaint_out' in source
    assert "repaint_telemetry.start()" in source
    assert '"memory": repaint_memory' in source


def test_gpu_acceptance_reports_rendered_vocal_alignment_measurement():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "vocal_alignment_measurements(vocal_out, project, track.sorted_notes())" in source
    assert '"alignment": alignment' in source
    assert 'first_voiced_onset_s' in source
    assert 'pitch_transition_s' in source



def test_gpu_acceptance_repaint_range_is_derived_and_outputs_are_nonsilent():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "bgm_seconds = bgm_info.frames / float(bgm_info.samplerate)" in source
    assert "start_s=repaint_start" in source
    assert "end_s=repaint_end" in source
    assert "start_s=2.0" not in source
    assert '"peak": round(peak, 6)' in source
    assert "peak < 1e-5" in source
    assert "silent or too short for real GPU acceptance" in source


def test_gpu_acceptance_preflight_covers_real_preprocess_and_main_components():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    for marker in [
        "soulx_preprocess_rosvot_rmvpe",
        "soulx_preprocess_rosvot",
        "soulx_preprocess_rwbd",
        "soulx_preprocess_zh_asr",
        "acestep_main_turbo",
        "acestep_main_vae",
        "acestep_main_text_encoder",
        "acestep_main_lm",
        "required_weight_dirs",
    ]:
        assert marker in source


def test_gpu_acceptance_uses_cuda_visible_mapping_and_writes_failure_report():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "query_cuda_visible_nvidia_gpu(0)" in source
    assert "query_cuda_visible_nvidia_gpu(self.index)" in source
    assert "sys.excepthook = write_unhandled_failure" in source
    assert '"failed_at"' in source


def test_gpu_acceptance_validates_timing_contracts_and_separation_stems():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "duration_validation" in source
    assert "expected_vocal_seconds" in source
    assert '"acestep_repaint": (audio_report["acestep"]["seconds"], 0.20)' in source
    assert "stem_report" in source
    assert "Demucs vocal stem is silent" in source or 'Demucs {stem_name} stem is silent' in source

def test_gpu_acceptance_vocal2bgm_exercises_explicit_complete_tracks():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert 'track_classes=["drums", "bass", "strings"]' in source
    assert '"music_track_classes": ["drums", "bass", "strings"]' in source


def test_gpu_acceptance_exercises_production_instrument_layer_adapter():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "ACEStepEngine.instrument_layer" in source
    assert '"task_type": "lego"' in source
    assert '"music_track": "drums"' in source
    assert '"acestep_instrument_layer": layer_out' in source


def test_gpu_acceptance_exercises_production_extract_adapter():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "ACEStepEngine.extract_stem" in source
    assert '"task_type": "extract"' in source
    assert '"music_track": "vocals"' in source
    assert '"acestep_extract": extract_out' in source


def test_gpu_acceptance_exercises_production_cover_adapter():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "ACEStepEngine.cover_generate" in source
    assert '"task_type": "cover"' in source
    assert '"cover_strength": 0.4' in source
    assert '"acestep_cover": cover_out' in source


def test_gpu_acceptance_exercises_production_text2music_adapter():
    source = Path("scripts/verify_local_gpu.py").read_text(encoding="utf-8")
    assert "ACEStepEngine(device=\"auto\").text_to_music" in source
    assert '"acestep_text2music_real_render"' in source
    assert '"task_type": "text2music"' in source
    assert '"acestep_text2music": text2music_out' in source
    assert '"acestep_text2music": (3.0, 0.35)' in source
    assert "text2music_telemetry.start()" in source
    assert '"memory": text2music_memory' in source


def test_gpu_longform_report_marks_zero_duration_delta_pass_and_documents_skipped_memory(tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("verify_gpu_longform", Path("scripts/verify_gpu_longform.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "DOCS_OUT", tmp_path)
    report = {
        "ok": True,
        "failures": [],
        "gpu": {"name": "Tesla T4", "memory_total": "15360 MiB", "driver_version": "580"},
        "memory_audit": {"ok": True, "skipped": True},
        "analysis": {
            "master": {
                "duration_s": 64.0,
                "ffmpeg_loudness": {"input_i": -14.0, "input_tp": -1.1},
                "max_abs_dc_offset": 0.0,
                "dc_energy_ratio": 0.0,
                "sub20hz_energy_ratio": 0.0,
                "ac_rms": 0.2,
            },
            "f0_acoustic": {"pitch": {"median_abs_error_cents": 5.0}},
            "asr": {"ok": True, "score": 0.8},
            "seams": {"ok": True, "worst_max_sample_step": 0.05},
            "video": {"duration_delta_s": 0.0},
            "tail": {"ok": True},
            "failures": [],
        },
    }

    module.write_report(report)
    text = (tmp_path / "REPORT.md").read_text(encoding="utf-8")

    assert "| MP4 duration delta | 0.0 s | <= 0.08 | PASS |" in text
    assert "`--skip-memory-audit`" in text
    assert "`None MiB`" not in text


def test_studio_demo_project_meets_pure_vocal_ballad_contract():
    import importlib.util

    from bdf_studio.core.editing import validate_project
    from bdf_studio.core.vocal_rendering import build_vocal_clip_render_plan
    from bdf_studio.engines.soulx import resolve_soulx_control_mode
    from bdf_studio.server.app import validate_project_editing_invariants

    spec = importlib.util.spec_from_file_location("render_gpu_studio_demo", Path("scripts/render_gpu_studio_demo.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    project = module.build_studio_demo_project("dry-run")
    validate_project(project)
    validate_project_editing_invariants(project)

    assert len(project.tracks) == 1
    vocal = project.tracks[0]
    assert vocal.unison_enabled is False
    assert vocal.room_distance == 0.0
    assert vocal.breaths == []
    assert [clip.start_ticks for clip in vocal.vocal_clips] == [
        module.BAR + module.CLIP_TICKS * idx for idx in range(module.NUM_CLIPS)
    ]
    assert all(clip.duration_ticks == module.CLIP_TICKS for clip in vocal.vocal_clips)

    specs = build_vocal_clip_render_plan(project, vocal)
    assert len(specs) == module.NUM_CLIPS
    assert all(resolve_soulx_control_mode(clip_spec.track) == "score" for clip_spec in specs)

    notes = sorted(vocal.notes, key=lambda n: n.start_ticks)
    assert len(notes) == 105
    assert sum(1 for note in notes if note.lyric != "-") == 96
    assert sum(1 for note in notes if note.lyric == "-") == 9
    assert all(note.duration_ticks >= 240 for note in notes)
    assert all(60 <= note.pitch <= 72 for note in notes)
    assert "".join(note.lyric for note in notes if note.lyric != "-") == module.DEMO_LYRICS

    phrases = []
    cur = [notes[0]]
    for prev, nxt in zip(notes, notes[1:], strict=False):
        gap_s = project.ticks_to_seconds(nxt.start_ticks) - project.ticks_to_seconds(prev.end_ticks)
        if gap_s > 0.02:
            phrases.append("".join(item.lyric for item in cur if item.lyric != "-"))
            cur = [nxt]
        else:
            cur.append(nxt)
    phrases.append("".join(item.lyric for item in cur if item.lyric != "-"))
    assert phrases == module.DEMO_LYRIC_PHRASES


def test_studio_demo_renderer_rejects_fixture_before_clearing(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("render_gpu_studio_demo", Path("scripts/render_gpu_studio_demo.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    with pytest.raises(RuntimeError, match="fixture mode is forbidden"):
        module.reject_fixture_mode()
    assert "BDF_STUDIO_CI_SYNTH_FIXTURE" not in os.environ


def test_validation_mp3_encoder_preserves_192k_contract_for_24khz_mono_sources(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from scripts import verify_gpu_longform

    commands = []

    def fake_run(cmd, **kwargs):
        commands.append(cmd)
        stdout = ""
        if cmd[0] == "ffprobe":
            import json

            stdout = json.dumps({"streams": [{"sample_rate": "48000", "channels": 2, "bit_rate": "192000"}]})
        return SimpleNamespace(returncode=0, stderr="", stdout=stdout)

    monkeypatch.setattr(verify_gpu_longform.subprocess, "run", fake_run)
    verify_gpu_longform.encode_mp3(Path("input.wav"), tmp_path / "out.mp3")

    cmd = commands[0]
    assert cmd[cmd.index("-ar") + 1] == "48000"
    assert cmd[cmd.index("-ac") + 1] == "2"
    assert cmd[cmd.index("-b:a") + 1] == "192k"
    assert cmd.index("-ar") < cmd.index("-b:a")


def test_validation_mp3_encoder_rejects_probe_that_violates_192k_contract(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from scripts import verify_gpu_longform

    def fake_run(cmd, **kwargs):
        stdout = ""
        if cmd[0] == "ffprobe":
            import json

            stdout = json.dumps({"streams": [{"sample_rate": "24000", "channels": 1, "bit_rate": "160000"}]})
        return SimpleNamespace(returncode=0, stderr="", stdout=stdout)

    monkeypatch.setattr(verify_gpu_longform.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="MP3 evidence contract violated"):
        verify_gpu_longform.encode_mp3(Path("input.wav"), tmp_path / "out.mp3")


def test_studio_mix_clarity_comparison_isolates_previous_mix_settings(tmp_path, monkeypatch):
    import importlib.util

    from bdf_studio.core.models import EffectInstance, Project, Track

    spec = importlib.util.spec_from_file_location("render_gpu_studio_demo", Path("scripts/render_gpu_studio_demo.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    project = Project(title="clarity")
    bgm = Track(name="ACE-Step BGM", type="accompaniment", volume=0.56, effects=[EffectInstance(type="eq3")])
    project.tracks = [Track(name="Lead"), bgm]
    rendered_versions = []

    def fake_export(variant, output):
        track = next(item for item in variant.tracks if item.id == bgm.id)
        rendered_versions.append((output.name, track.volume, len(track.effects)))
        output.write_bytes(b"wav")

    def fake_asr(path):
        improved = "pocket" in path.name
        return {"ok": True, "hits": 69 if improved else 46, "total": 74, "score": 0.932 if improved else 0.622}

    monkeypatch.setattr(module, "export_master_wav", fake_export)
    monkeypatch.setattr(module, "asr_studio_demo", fake_asr)
    result = module.studio_mix_clarity_comparison(project, bgm, tmp_path)

    assert result["ok"] is True
    assert result["hit_delta"] == 23
    assert rendered_versions == [("pocket_v056_eq.wav", 0.56, 1), ("previous_v066_no_eq.wav", 0.66, 0)]


def test_repaint_interior_metrics_rejects_silent_hole_and_accepts_healthy_audio(tmp_path):
    import numpy as np
    import soundfile as sf

    from scripts import verify_gpu_v02_matrix as matrix

    sr = 16000
    t = np.arange(sr * 12, dtype=np.float32) / sr
    before = 0.25 * np.sin(2.0 * np.pi * 220.0 * t)
    collapsed = before.copy()
    collapsed[5 * sr:10 * sr] = 0.0005 * np.sin(2.0 * np.pi * 220.0 * t[5 * sr:10 * sr])
    healthy = before.copy()
    healthy[5 * sr:10 * sr] = 0.22 * np.sin(2.0 * np.pi * 330.0 * t[5 * sr:10 * sr])

    before_path = tmp_path / "before.wav"
    collapsed_path = tmp_path / "collapsed.wav"
    healthy_path = tmp_path / "healthy.wav"
    sf.write(before_path, before, sr)
    sf.write(collapsed_path, collapsed, sr)
    sf.write(healthy_path, healthy, sr)

    bad = matrix.repaint_interior_metrics(before_path, collapsed_path, 5.0, 10.0)
    assert bad["ok"] is False
    assert bad["after_rms_db"] < -35.0
    assert bad["rms_ratio"] < 0.20

    good = matrix.repaint_interior_metrics(before_path, healthy_path, 5.0, 10.0)
    assert good["ok"] is True
    assert good["after_rms_db"] >= -35.0
    assert good["rms_ratio"] >= 0.20


def test_gpu_v02_matrix_includes_complete_runner_smoke_contract():
    source = Path("scripts/verify_gpu_v02_matrix.py").read_text(encoding="utf-8")
    assert "def validate_complete(base: str, source: Path)" in source
    assert '"vocal2bgm"' in source
    assert '"music_track_classes": ["drums", "bass", "keyboard"]' in source
    assert "complete_vocal_source_192k.mp3" in source
    assert "complete_bgm_192k.mp3" in source
    assert '"inference_steps": default_inference_steps_for_task("complete")' in source
    assert '"guidance_scale": default_guidance_scale_for_task("complete")' in source
    assert '"dcw_enabled": default_dcw_enabled_for_task("complete")' in source
    assert '"shift": default_shift_for_task("complete")' in source
    assert '("complete", complete_source, validate_complete)' in source

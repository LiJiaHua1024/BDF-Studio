import asyncio
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

import bdf_studio.core.vocal_rendering as vocal_rendering_module
import bdf_studio.server.app as app_module
from bdf_studio.core.audio import read_audio
from bdf_studio.core.models import (
    Breath,
    Note,
    RenderJobStatus,
    RenderMode,
    TempoPoint,
    VocalClip,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.exporters.master import export_master_wav
from bdf_studio.server.render_service import RenderService


def make_two_clip_project(store):
    project = store.create("clip-local-render")
    track = project.tracks[0]
    first = VocalClip(start_ticks=0, duration_ticks=960, name="A")
    second = VocalClip(start_ticks=2880, duration_ticks=480, name="B")
    track.vocal_clips = [first, second]
    track.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=first.id),
        Note(start_ticks=480, duration_ticks=480, pitch=64, lyric="好", clip_id=first.id),
        Note(start_ticks=2880, duration_ticks=480, pitch=67, lyric="呀", clip_id=second.id),
    ]
    store.save(project)
    return project, track, first, second


def test_clip_local_render_assembles_timeline_and_reuses_unchanged_clip_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, track, first, second = make_two_clip_project(store)
    service = RenderService(store, tmp_path / "renders")
    calls = []
    original = service.vocal_engine.render_score

    def counting_render(project_arg, track_arg, output_path, **kwargs):
        calls.append(([note.start_ticks for note in track_arg.notes], track_arg.automation.model_dump(mode="json")))
        return original(project_arg, track_arg, output_path, **kwargs)

    service.vocal_engine.render_score = counting_render
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == "completed", result.error
    assert len(calls) == 2
    assert calls[0][0] == [0, 480]
    assert calls[1][0] == [0]
    assert "clip-local 2 clip(s), 0 cache reuse(s)" in result.message

    stored = store.get(project.id)
    stored_track = stored.track(track.id)
    clips = {clip.id: clip for clip in stored_track.vocal_clips}
    assert clips[first.id].render_path and clips[second.id].render_path
    assert clips[first.id].render_fingerprint != clips[second.id].render_fingerprint
    assert Path(clips[first.id].render_path).exists()
    assert Path(clips[second.id].render_path).exists()

    audio, sr = read_audio(Path(result.output_path))
    first_region = audio[int(0.05 * sr):int(0.45 * sr)]
    gap_region = audio[int(1.20 * sr):int(2.70 * sr)]
    second_region = audio[int(3.02 * sr):int(3.40 * sr)]
    assert float(np.max(np.abs(first_region))) > 0.01
    assert float(np.max(np.abs(gap_region))) < 1e-5
    assert float(np.max(np.abs(second_region))) > 0.01

    first_path_before = clips[first.id].render_path
    second_path_before = clips[second.id].render_path
    first_fingerprint_before = clips[first.id].render_fingerprint
    calls.clear()
    edited = store.get(project.id)
    edited_track = edited.track(track.id)
    edited_track.notes[-1].pitch = 72
    store.save(edited)
    rerun = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    rerun_result = asyncio.run(service.run_vocal_render(rerun.id))
    assert rerun_result.status == "completed", rerun_result.error
    assert len(calls) == 1
    assert calls[0][0] == [0]
    assert "clip-local 2 clip(s), 1 cache reuse(s)" in rerun_result.message

    stored = store.get(project.id)
    clips = {clip.id: clip for clip in stored.track(track.id).vocal_clips}
    assert clips[first.id].render_path == first_path_before
    assert clips[first.id].render_fingerprint == first_fingerprint_before
    assert clips[second.id].render_path != second_path_before



def render_two_clip_fixture(monkeypatch, tmp_path, mutate=None):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, track, first, second = make_two_clip_project(store)
    if mutate:
        mutate(project, track, first, second)
        store.save(project)
    service = RenderService(store, tmp_path / "renders")
    calls = []
    original = service.vocal_engine.render_score

    def counting_render(project_arg, track_arg, output_path, **kwargs):
        calls.append([note.start_ticks for note in track_arg.notes])
        return original(project_arg, track_arg, output_path, **kwargs)

    service.vocal_engine.render_score = counting_render
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    return project, track, first, second, result, calls


def test_integer_piece_curved_tempo_uses_exact_clip_local_render(monkeypatch, tmp_path):
    def curve(project, track, first, second):
        project.tempo_map = [TempoPoint(ticks=1920, bpm=150, curve="linear", curve_mid_bpm=90)]
    project, track, first, second, result, calls = render_two_clip_fixture(monkeypatch, tmp_path, curve)
    assert result.status == "completed", result.error
    assert "clip-local 2 clip(s)" in result.message
    assert calls == [[0, 480], [0]]


def test_fractional_piece_curved_tempo_uses_scaled_exact_clip_local_render(monkeypatch, tmp_path):
    def curve(project, track, first, second):
        project.tempo_map = [TempoPoint(ticks=480, bpm=150, curve="linear", curve_mid_bpm=90)]
    project, track, first, second, result, calls = render_two_clip_fixture(monkeypatch, tmp_path, curve)
    assert result.status == "completed", result.error
    assert "clip-local 2 clip(s)" in result.message
    assert calls == [[0, 480 * 64], [0]]


def test_translated_expanded_curved_tempo_timing_matches_global_exactly(monkeypatch, tmp_path):
    store = ProjectStore(tmp_path / "projects")
    project, track, first, second = make_two_clip_project(store)
    project.tempo_map = [TempoPoint(ticks=1920, bpm=150, curve="linear", curve_mid_bpm=90)]
    from bdf_studio.core.vocal_rendering import build_vocal_clip_render_input
    spec = build_vocal_clip_render_input(project, track, second)
    offset = int(second.start_ticks)
    for ticks in [0, 1, 17.5, 30, 61.25, 240, 959.75]:
        expected = project.ticks_to_seconds(offset + ticks) - project.ticks_to_seconds(offset)
        actual = spec.project.ticks_to_seconds(ticks)
        assert actual == pytest.approx(expected, abs=1e-9)
        assert spec.project.bpm_at(ticks) == pytest.approx(project.bpm_at(offset + ticks), abs=1e-9)


def test_fractional_piece_curved_tempo_scaled_timing_matches_global_exactly(monkeypatch, tmp_path):
    store = ProjectStore(tmp_path / "projects")
    project, track, first, second = make_two_clip_project(store)
    project.tempo_map = [TempoPoint(ticks=480, bpm=150, curve="linear", curve_mid_bpm=90)]
    from bdf_studio.core.vocal_rendering import build_vocal_clip_render_input
    spec = build_vocal_clip_render_input(project, track, first)
    assert spec.project.ppq == project.ppq * 64
    assert [(note.start_ticks, note.duration_ticks) for note in spec.track.notes] == [(0, 480 * 64), (480 * 64, 480 * 64)]
    offset = int(first.start_ticks)
    scale = 64
    for ticks in [0, 1, 3.75, 7.5, 17.5, 30, 61.25, 240, 959.75]:
        expected = project.ticks_to_seconds(offset + ticks) - project.ticks_to_seconds(offset)
        actual = spec.project.ticks_to_seconds(ticks * scale)
        assert actual == pytest.approx(expected, abs=2e-9)
        assert spec.project.bpm_at(ticks * scale) == pytest.approx(project.bpm_at(offset + ticks), abs=2e-9)


def test_disabled_clip_is_excluded_from_clip_local_render(monkeypatch, tmp_path):
    def disable(project, track, first, second):
        second.disabled = True
    project, track, first, second, result, calls = render_two_clip_fixture(monkeypatch, tmp_path, disable)
    assert result.status == "completed", result.error
    assert calls == [[0, 480]]
    audio, sr = read_audio(Path(result.output_path))
    assert float(np.max(np.abs(audio[int(0.05 * sr):int(0.45 * sr)]))) > 0.01
    assert len(audio) < int(3.0 * sr)


def test_step_tempo_positions_clips_on_global_timeline(monkeypatch, tmp_path):
    def tempo(project, track, first, second):
        project.tempo_map = [TempoPoint(ticks=1920, bpm=60)]
    project, track, first, second, result, calls = render_two_clip_fixture(monkeypatch, tmp_path, tempo)
    assert result.status == "completed", result.error
    assert calls == [[0, 480], [0]]
    audio, sr = read_audio(Path(result.output_path))
    # 2880 ticks is 4 seconds with 120 BPM before tick 1920 and 60 BPM after it.
    assert float(np.max(np.abs(audio[int(3.10 * sr):int(3.80 * sr)]))) < 1e-5
    assert float(np.max(np.abs(audio[int(4.02 * sr):int(4.40 * sr)]))) > 0.01



def silence_audio_file(path: str):
    audio, sr = read_audio(Path(path))
    sf.write(str(path), np.zeros_like(audio), sr, subtype="PCM_24")


def rendered_two_clip_state(monkeypatch, tmp_path, mutate=None):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, track, first, second = make_two_clip_project(store)
    if mutate:
        mutate(project, track, first, second)
        store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == "completed", result.error
    return store, service, project.id, track.id, first.id, second.id, result


def test_master_export_uses_fresh_independent_vocal_clip_sources(monkeypatch, tmp_path):
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path)
    project = store.get(project_id)
    track = project.track(track_id)
    assert track.vocal_render_mode == "clip_local"
    silence_audio_file(track.render_path)
    output = tmp_path / "master.wav"
    export_master_wav(project, output, sample_rate=48000)
    audio, sr = read_audio(output)
    assert float(np.max(np.abs(audio[int(0.05 * sr):int(0.45 * sr)]))) > 0.01
    assert float(np.max(np.abs(audio[int(3.02 * sr):int(3.40 * sr)]))) > 0.01


def test_master_export_omits_disabled_clip_without_rerender(monkeypatch, tmp_path):
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path)
    project = store.get(project_id)
    track = project.track(track_id)
    track.vocal_clips[1].disabled = True
    silence_audio_file(track.render_path)
    output = tmp_path / "master.wav"
    export_master_wav(project, output, sample_rate=48000)
    audio, sr = read_audio(output)
    assert float(np.max(np.abs(audio[int(0.05 * sr):int(0.45 * sr)]))) > 0.01
    assert len(audio) < int(3.0 * sr) or float(np.max(np.abs(audio[int(3.02 * sr):int(3.40 * sr)]))) < 1e-5


def test_master_export_falls_back_to_track_render_when_one_clip_input_is_stale(monkeypatch, tmp_path):
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path)
    project = store.get(project_id)
    track = project.track(track_id)
    for clip in track.vocal_clips:
        silence_audio_file(clip.render_path)
    track.notes[-1].pitch += 1
    output = tmp_path / "master.wav"
    export_master_wav(project, output, sample_rate=48000)
    audio, sr = read_audio(output)
    assert float(np.max(np.abs(audio[int(3.02 * sr):int(3.40 * sr)]))) > 0.01


def test_master_export_positions_independent_clips_with_tempo_map(monkeypatch, tmp_path):
    def tempo(project, track, first, second):
        project.tempo_map = [TempoPoint(ticks=1920, bpm=60)]
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path, tempo)
    project = store.get(project_id)
    track = project.track(track_id)
    assert track.vocal_render_mode == "clip_local"
    silence_audio_file(track.render_path)
    output = tmp_path / "master.wav"
    export_master_wav(project, output, sample_rate=48000)
    audio, sr = read_audio(output)
    assert float(np.max(np.abs(audio[int(3.10 * sr):int(3.80 * sr)]))) < 1e-5
    assert float(np.max(np.abs(audio[int(4.02 * sr):int(4.40 * sr)]))) > 0.01


def test_whole_track_fallback_mode_does_not_use_stale_clip_provenance(monkeypatch, tmp_path):
    def invalid_initial_melisma(project, track, first, second):
        track.notes[0].lyric = "-"
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path, invalid_initial_melisma)
    project = store.get(project_id)
    track = project.track(track_id)
    assert track.vocal_render_mode == "whole_track"
    for clip in track.vocal_clips:
        clip.render_path = str(tmp_path / "silent-clip.wav")
        clip.render_fingerprint = "stale"
    sf.write(str(tmp_path / "silent-clip.wav"), np.zeros(4800), 48000, subtype="PCM_24")
    output = tmp_path / "master.wav"
    export_master_wav(project, output, sample_rate=48000)
    audio, sr = read_audio(output)
    assert float(np.max(np.abs(audio[:int(1.0 * sr)]))) > 0.01


def test_independent_vocal_mix_respects_tempo_positions(monkeypatch, tmp_path):
    def tempo(project, track, first, second):
        project.tempo_map = [TempoPoint(ticks=1920, bpm=60)]
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path, tempo)
    project = store.get(project_id)
    track = project.track(track_id)
    from bdf_studio.core.vocal_rendering import build_independent_vocal_mix
    mix = build_independent_vocal_mix(project, track, tmp_path / "mixes")
    assert mix is not None
    audio, sr = read_audio(mix)
    assert float(np.max(np.abs(audio[int(3.10 * sr):int(3.80 * sr)]))) < 1e-5
    assert float(np.max(np.abs(audio[int(4.02 * sr):int(4.40 * sr)]))) > 0.01


def test_independent_vocal_mix_matches_assembly_peak_and_channel_widening(monkeypatch, tmp_path):
    import bdf_studio.core.vocal_rendering as vocal_rendering
    from bdf_studio.core.vocal_rendering import build_independent_vocal_mix

    store = ProjectStore(tmp_path / "projects")
    project = store.create("independent-mix-edges")
    track = project.tracks[0]
    first = VocalClip(start_ticks=0, duration_ticks=960, name="mono")
    second = VocalClip(start_ticks=0, duration_ticks=960, name="stereo")
    mono_path = tmp_path / "mono.wav"
    stereo_path = tmp_path / "stereo.wav"
    sf.write(str(mono_path), np.full(4800, 0.8, dtype=np.float32), 48000, subtype="PCM_24")
    sf.write(str(stereo_path), np.full((2400, 2), 0.5, dtype=np.float32), 48000, subtype="PCM_24")
    monkeypatch.setattr(
        vocal_rendering,
        "independent_vocal_clip_render_sources",
        lambda project_arg, track_arg, allow_unowned_breaths=False: [(first, mono_path), (second, stereo_path)],
    )
    mix = build_independent_vocal_mix(project, track, tmp_path / "mixes")
    assert mix is not None
    audio, sr = read_audio(mix)
    assert sr == 48000
    assert audio.ndim == 2 and audio.shape[1] == 2
    scale = 0.98 / 1.3
    assert float(np.max(np.abs(audio[:2400]))) == pytest.approx(0.98, abs=2e-3)
    assert audio[3000, 0] == pytest.approx(0.8 * scale, abs=2e-3)
    assert audio[3000, 1] == pytest.approx(0.8 * scale, abs=2e-3)


def test_independent_sources_conservatively_reject_gap_breath_overlay(monkeypatch, tmp_path):
    def gap_breath(project, track, first, second):
        track.breaths = [Breath(start_ticks=first.end_ticks, duration_ticks=240)]

    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path, gap_breath)
    assert result.status == "completed", result.error
    assert "clip-local 2 clip(s)" in result.message
    project = store.get(project_id)
    track = project.track(track_id)
    assert track.vocal_render_mode == "clip_local"
    from bdf_studio.core.vocal_rendering import independent_vocal_clip_render_sources
    assert independent_vocal_clip_render_sources(project, track) is None


def test_independent_generation_mix_applies_gap_breath_overlay_and_invalidates_on_edit(monkeypatch, tmp_path):
    rng = np.random.default_rng(339)
    reference_path = tmp_path / "breath-reference.wav"
    reference_noise = np.zeros(48000 * 2, dtype=np.float32)
    for burst_start in (12000, 24000, 36000):
        reference_noise[burst_start:burst_start + 2400] += (rng.standard_normal(2400) * 0.05).astype(np.float32)
    sf.write(str(reference_path), reference_noise, 48000, subtype="PCM_24")

    def gap_breath(project, track, first, second):
        track.reference_voice_path = str(reference_path)
        track.breaths = [Breath(start_ticks=first.end_ticks, duration_ticks=240, intensity=0.9)]

    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path, gap_breath)
    assert result.status == "completed", result.error
    assert "clip-local 2 clip(s)" in result.message
    project = store.get(project_id)
    track = project.track(track_id)
    from bdf_studio.core.vocal_rendering import (
        build_independent_vocal_mix,
        independent_vocal_clip_render_sources,
    )
    assert independent_vocal_clip_render_sources(project, track) is None

    mix = build_independent_vocal_mix(project, track, tmp_path / "mixes")
    assert mix is not None
    assert build_independent_vocal_mix(project, track, tmp_path / "mixes") == mix
    mixed_audio, mixed_sr = read_audio(mix)
    assembled_audio, assembled_sr = read_audio(Path(result.output_path))
    assert mixed_sr == assembled_sr
    assert len(mixed_audio) == len(assembled_audio)
    assert np.max(np.abs(mixed_audio - assembled_audio)) < 3e-4
    overlay = mixed_audio[int(1.01 * mixed_sr):int(1.11 * mixed_sr)]
    assert float(np.max(np.abs(overlay))) > 1e-4

    track.breaths[0].intensity = 0.25
    changed = build_independent_vocal_mix(project, track, tmp_path / "mixes")
    assert changed is not None and changed != mix
    changed_audio, _ = read_audio(changed)
    changed_overlay = changed_audio[int(1.01 * mixed_sr):int(1.11 * mixed_sr)]
    assert float(np.max(np.abs(changed_overlay - overlay))) > 1e-5

    silence_audio_file(track.render_path)
    first_export = tmp_path / "independent-overlay-master.wav"
    export_master_wav(project, first_export, sample_rate=48000)
    first_master, master_sr = read_audio(first_export)
    overlay_slice = first_master[int(1.01 * master_sr):int(1.11 * master_sr)]
    vocal_slice = first_master[int(0.05 * master_sr):int(0.45 * master_sr)]
    overlay_rms = float(np.sqrt(np.mean(np.square(overlay_slice))))
    vocal_rms = float(np.sqrt(np.mean(np.square(vocal_slice))))
    assert overlay_rms > 1e-5
    assert vocal_rms > 1e-4
    assert overlay_rms / vocal_rms > 1e-3


def test_vocal2bgm_track_source_reuses_fresh_independent_mix(monkeypatch, tmp_path):
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path)
    project = store.get(project_id)
    track = project.track(track_id)
    Path(track.render_path).unlink()
    job = service.create_job(project_id, RenderMode.VOCAL2BGM, track_id, caption="backing")
    assert "vocal_independent_mixes" in job.source_audio
    assert "independent-vocal-mix-" in job.source_audio
    assert Path(job.source_audio).exists()

    edited = store.get(project_id)
    edited.tracks[0].notes[-1].pitch += 1
    store.save(edited)
    with pytest.raises(ValueError, match="stale"):
        service.create_job(project_id, RenderMode.VOCAL2BGM, track_id, caption="backing")


def test_rendered_f0_uses_independent_mix_without_assembled_render(monkeypatch, tmp_path):
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path)
    project = store.get(project_id)
    track = project.track(track_id)
    Path(track.render_path).unlink()
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "render_service", service)
    seen = []

    def fake_extract(path):
        seen.append(str(path))
        return [0.0, 0.01], [220.0, None]

    monkeypatch.setattr(vocal_rendering_module, "extract_f0", fake_extract)
    client = TestClient(app_module.app)
    response = client.get(f"/api/projects/{project_id}/tracks/{track_id}/rendered-f0")
    assert response.status_code == 200, response.text
    assert response.json()["source"] == "fresh-independent-clip-f0"
    assert seen and "vocal_independent_mixes" in seen[0]

    edited = store.get(project_id)
    edited.tracks[0].notes[-1].pitch += 1
    store.save(edited)
    response = client.get(f"/api/projects/{project_id}/tracks/{track_id}/rendered-f0")
    assert response.status_code == 409


@pytest.mark.parametrize("corruption", ["missing", "bad-header", "bad-payload", "missing-sidecar"])
def test_independent_mix_job_source_rebuilds_missing_or_corrupt_cache(monkeypatch, tmp_path, corruption):
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path)
    job = service.create_job(project_id, RenderMode.VOCAL2BGM, track_id, caption="backing")
    path = Path(job.source_audio)
    assert "vocal_independent_mixes" in str(path)
    original_bytes = path.read_bytes()
    if corruption == "bad-header":
        path.write_bytes(b"corrupt-cache")
    elif corruption == "bad-payload":
        mutated = bytearray(original_bytes)
        mutated[-16] ^= 0xFF
        path.write_bytes(bytes(mutated))
    elif corruption == "missing-sidecar":
        Path(str(path) + ".sha256").unlink()
    else:
        path.unlink()

    calls = []

    async def fake_music_generation(*args):
        calls.append(args)
        return job

    monkeypatch.setattr(service, "run_music_generation", fake_music_generation)
    asyncio.run(service.recovery_coro(job))
    assert calls and calls[0][1] == str(path)
    assert path.read_bytes() == original_bytes
    assert Path(str(path) + ".sha256").read_text(encoding="utf-8").strip()


def test_independent_mix_job_source_refuses_changed_input_substitution(monkeypatch, tmp_path):
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path)
    job = service.create_job(project_id, RenderMode.VOCAL2BGM, track_id, caption="backing")
    path = Path(job.source_audio)
    path.unlink()

    edited = store.get(project_id)
    edited.tracks[0].notes[-1].pitch += 1
    store.save(edited)

    async def fake_music_generation(*args):
        raise AssertionError("changed input must not be substituted")

    monkeypatch.setattr(service, "run_music_generation", fake_music_generation)
    with pytest.raises(ValueError, match="recreate the generation job"):
        asyncio.run(service.recovery_coro(job))
    assert not path.exists()


def test_restart_recovery_rebuilds_payload_corrupted_independent_mix(monkeypatch, tmp_path):
    store, service, project_id, track_id, first_id, second_id, result = rendered_two_clip_state(monkeypatch, tmp_path)
    job = service.create_job(project_id, RenderMode.VOCAL2BGM, track_id, caption="backing")
    path = Path(job.source_audio)
    original_bytes = path.read_bytes()
    mutated = bytearray(original_bytes)
    mutated[-16] ^= 0xFF
    path.write_bytes(bytes(mutated))
    service.jobs[job.id].status = RenderJobStatus.RUNNING
    service._publish_job(service.jobs[job.id])

    recovered_service = RenderService(store, tmp_path / "renders")
    recovered = recovered_service.recover_interrupted_jobs()
    assert [item.id for item in recovered] == [job.id]
    calls = []

    async def fake_music_generation(*args):
        calls.append(args)
        return recovered[0]

    monkeypatch.setattr(recovered_service, "run_music_generation", fake_music_generation)
    asyncio.run(recovered_service.recovery_coro(recovered[0]))
    assert calls and calls[0][1] == str(path)
    assert path.read_bytes() == original_bytes


def test_clip_local_preroll_preserves_initial_consonant_and_aligns_after_move(monkeypatch, tmp_path):
    import shutil

    from bdf_studio.core.vocal_rendering import (
        CLIP_RENDER_PREROLL_SECONDS,
        position_vocal_clip_audio,
    )
    from bdf_studio.exporters.master import _track_audio_buffers

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project, track, first, second = make_two_clip_project(store)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == "completed", result.error

    stored = store.get(project.id)
    clips = {clip.id: clip for clip in stored.track(track.id).vocal_clips}
    assert clips[first.id].render_preroll_seconds == 0.0
    assert clips[second.id].render_preroll_seconds == pytest.approx(CLIP_RENDER_PREROLL_SECONDS)

    # Exporter buffer assembly uses independent clip sources with negative preroll offset.
    buffers = _track_audio_buffers(stored, stored.track(track.id), 48000)
    assert len(buffers) == 1
    rendered, sr = buffers[0]
    pre_clip2 = rendered[int(2.86 * sr):int(2.89 * sr)]
    clip2_note = rendered[int(3.05 * sr):int(3.35 * sr)]
    assert float(np.max(np.abs(pre_clip2))) < 1e-5
    assert float(np.max(np.abs(clip2_note))) > 0.01

    if shutil.which("ffmpeg"):
        master_wav = tmp_path / "master_preroll.wav"
        export_master_wav(stored, master_wav)
        master, master_sr = read_audio(master_wav)
        assert float(np.max(np.abs(master[int(2.86 * master_sr):int(2.89 * master_sr)]))) < 1e-5
        assert float(np.max(np.abs(master[int(3.05 * master_sr):int(3.35 * master_sr)]))) > 0.01

    clip2_data, clip2_sr = read_audio(Path(clips[second.id].render_path))
    offset, aligned = position_vocal_clip_audio(stored, 0, clips[second.id].render_preroll_seconds, clip2_data, clip2_sr)
    assert offset == 0
    assert float(np.max(np.abs(aligned[int(0.05 * clip2_sr):int(0.35 * clip2_sr)]))) > 0.01

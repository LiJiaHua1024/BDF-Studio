import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.audio import read_audio
from bdf_studio.core.models import (
    AudioClip,
    Breath,
    EffectInstance,
    EnvelopePoint,
    EQ3Band,
    EQ3Settings,
    Note,
    Project,
    RenderJob,
    RenderJobStatus,
    RenderMode,
    Track,
    TrackType,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.render_fingerprint import vocal_render_input_hash
from bdf_studio.engines.fixture import FixtureMusicEngine, FixtureVocalEngine
from bdf_studio.exporters.master import render_master_range_input
from bdf_studio.server.render_service import RenderService


def test_fixture_engine_requires_explicit_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("BDF_STUDIO_CI_SYNTH_FIXTURE", raising=False)
    monkeypatch.delenv("BDF_STUDIO_CI_SYNTH_FIXTURE", raising=False)
    project_store = ProjectStore(tmp_path / "projects")
    project = project_store.create("fixture")
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    project_store.save(project)
    with pytest.raises(RuntimeError, match="BDF_STUDIO_CI_SYNTH_FIXTURE"):
        FixtureVocalEngine().render_score(project, track, tmp_path / "x.wav")


def test_explicit_ci_fixture_renders_wav_and_diagnostic(monkeypatch, tmp_path):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture")
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=64, lyric="好"))
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == "completed"
    assert Path(result.output_path).exists()
    assert Path(result.diagnostic_path).exists()
    assert Path(result.output_path).stat().st_size > 1000
    f0_path = Path(result.output_path).parent / "f0.json"
    assert f0_path.exists()
    f0_payload = json.loads(f0_path.read_text(encoding="utf-8"))
    assert len(f0_payload["times"]) == len(f0_payload["f0_hz"]) > 10
    assert result.acoustic_metrics_path is not None
    assert Path(result.acoustic_metrics_path).exists()
    assert result.acoustic_metrics["onset"]["measured_count"] == 2
    assert result.acoustic_metrics["pitch"]["measured_frame_count"] > 20
    assert result.acoustic_metrics["pitch"]["median_abs_error_cents"] <= 30
    stored = store.get(project.id)
    stored_track = stored.track(track.id)
    assert stored_track.render_fingerprint == vocal_render_input_hash(stored, stored_track)

    calls = 0
    original_render = service.vocal_engine.render_score
    def counting_render(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original_render(*args, **kwargs)
    service.vocal_engine.render_score = counting_render
    recovered = asyncio.run(service.run_vocal_render(job.id))
    assert recovered.status == RenderJobStatus.COMPLETED
    assert "adopted existing recovered vocal render" in recovered.message
    assert calls == 0

    stored = store.get(project.id)
    stored.track(track.id).notes[0].lyric = "好"
    store.save(stored)
    changed = asyncio.run(service.run_vocal_render(job.id))
    assert changed.status == RenderJobStatus.COMPLETED
    assert calls == 1


def test_acoustic_metrics_truthfully_marks_same_pitch_contiguous_onset_ambiguous():
    from bdf_studio.core.diagnostics import measure_note_onsets_from_f0

    store = ProjectStore(_tmp_path := Path("/tmp/bdf_studio_acoustic_unit"))
    project = store.create("acoustic-unit")
    track = project.add_track(Track(name="Lead"))
    first = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    second = track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="好"))
    times = np.arange(0.0, 1.0, 0.01)
    f0 = np.full_like(times, 261.6255653, dtype=float)
    rows = measure_note_onsets_from_f0(project, [first, second], times, f0)
    assert rows[0]["status"] == "measured"
    assert rows[1]["status"] == "unmeasured"
    assert "ambiguous" in rows[1]["reason"]


def test_dynamic_automation_postprocesses_fixture_render(monkeypatch, tmp_path):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture")
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="好"))
    track.automation.dynamic = [
        EnvelopePoint(ticks=0, value=0.0),
        EnvelopePoint(ticks=960, value=1.0),
    ]
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == "completed"
    assert result.message == "completed with Dynamic post-processing"
    audio, sr = read_audio(Path(result.output_path))
    first_note = audio[int(0.05 * sr):int(0.42 * sr)]
    second_note = audio[int(0.55 * sr):int(0.92 * sr)]
    first_rms = float(np.sqrt(np.mean(first_note ** 2)))
    second_rms = float(np.sqrt(np.mean(second_note ** 2)))
    assert second_rms / first_rms > 1.4


def test_acestep_vocal2bgm_uses_complete_task_not_cover():
    source = Path("bdf_studio/engines/acestep.py").read_text(encoding="utf-8")
    vocal_fn = source.split("def vocal_to_bgm", 1)[1].split("def instrument_layer", 1)[0]
    assert '"task_type": "complete"' in vocal_fn
    assert '"task_type": "cover"' not in vocal_fn
    assert '"complete_tracks": ",".join(tracks)' in vocal_fn
    assert 'normalize_complete_track_classes(track_classes)' in vocal_fn


def test_acestep_complete_track_class_normalization_contract():
    from bdf_studio.engines.acestep import normalize_complete_track_classes

    assert normalize_complete_track_classes(None) == ["drums", "bass", "keyboard", "guitar"]
    assert normalize_complete_track_classes(" Drums, strings,drums ") == ["drums", "strings"]
    assert normalize_complete_track_classes(["backing_vocals", "synth"]) == ["backing_vocals", "synth"]
    with pytest.raises(ValueError, match="unsupported ACE-Step accompaniment track"):
        normalize_complete_track_classes(["drums", "kazoo"])
    with pytest.raises(ValueError, match="at least one"):
        normalize_complete_track_classes([""])
    with pytest.raises(ValueError, match="at least one"):
        normalize_complete_track_classes("")


def test_acestep_lego_instrument_layer_contract():
    from bdf_studio.engines.acestep import (
        ACESTEP_INSTRUMENT_TRACK_NAMES,
        normalize_instrument_track_name,
    )

    assert "vocals" not in ACESTEP_INSTRUMENT_TRACK_NAMES
    assert "backing_vocals" not in ACESTEP_INSTRUMENT_TRACK_NAMES
    assert len(ACESTEP_INSTRUMENT_TRACK_NAMES) == 10
    assert normalize_instrument_track_name(" Strings ") == "strings"
    assert normalize_instrument_track_name("backing_vocals") == "backing_vocals"
    assert normalize_instrument_track_name(" Vocals ") == "vocals"
    with pytest.raises(ValueError, match="unsupported ACE-Step instrument layer"):
        normalize_instrument_track_name("kazoo")
    source = Path("bdf_studio/engines/acestep.py").read_text(encoding="utf-8")
    layer_fn = source.split("def instrument_layer", 1)[1].split("def repaint", 1)[0]
    assert '"task_type": "lego"' in layer_fn
    assert '"instruction": "Generate the " + track.upper() + " track based on the audio context:"' in layer_fn
    assert '"lego_track"' not in layer_fn
    assert '"instrumental": not vocal_layer' in layer_fn
    assert '"lyrics": lyric_text if vocal_layer else "[Instrumental]"' in layer_fn
    assert '"task_type": "complete"' not in layer_fn


def test_render_jobs_persist_and_interrupted_vocal_job_requeues(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("durable")
    track = project.tracks[0]
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    service.jobs[job.id].status = RenderJobStatus.RUNNING
    service._publish_job(service.jobs[job.id])

    recovered_service = RenderService(store, tmp_path / "renders")
    recovered = recovered_service.recover_interrupted_jobs()
    assert [item.id for item in recovered] == [job.id]
    assert recovered_service.jobs[job.id].status == RenderJobStatus.QUEUED
    assert recovered_service.jobs[job.id].message == "requeued after backend restart"
    assert recovered_service.recover_interrupted_jobs() == []
    result = asyncio.run(recovered_service.recovery_coro(recovered[0]))
    assert result.status == RenderJobStatus.COMPLETED
    assert Path(result.output_path).exists()


def test_unrecoverable_interrupted_music_job_fails_loudly(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("legacy-durable")
    service = RenderService(store, tmp_path / "renders")
    job = RenderJob(project_id=project.id, mode=RenderMode.VOCAL2BGM)
    service.jobs[job.id] = job
    service.jobs[job.id].status = RenderJobStatus.RUNNING
    service._publish_job(service.jobs[job.id])

    recovered = RenderService(store, tmp_path / "renders")
    assert recovered.recover_interrupted_jobs() == []
    assert recovered.jobs[job.id].status == RenderJobStatus.FAILED
    assert "backend restarted" in recovered.jobs[job.id].error
    assert "automatic requeue" in recovered.jobs[job.id].error


def test_music_job_recovery_parameters_are_durable(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("music-durable")
    accompaniment = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT))
    accompaniment.clips.append(AudioClip(path="/tmp/source.wav", start_ticks=0, duration_ticks=1920))
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(
        project.id,
        RenderMode.REPAINT,
        source_audio="/tmp/source.wav",
        caption="warmer drums",
        start_s=1.25,
        end_s=2.5,
    )
    service.jobs[job.id].status = RenderJobStatus.RUNNING
    service._publish_job(service.jobs[job.id])

    recovered_service = RenderService(store, tmp_path / "renders")
    recovered = recovered_service.recover_interrupted_jobs()
    assert [item.id for item in recovered] == [job.id]
    restored = recovered[0]
    assert restored.source_audio == "/tmp/source.wav"
    assert restored.caption == "warmer drums"
    assert restored.start_s == 1.25
    assert restored.end_s == 2.5
    assert restored.clip_id is not None
    assert restored.source_start_s == pytest.approx(1.25)
    assert restored.source_end_s == pytest.approx(2.0)


def test_air_automation_postprocesses_fixture_render(monkeypatch, tmp_path):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture")
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.automation.air = [EnvelopePoint(ticks=0, value=1.0)]
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == "completed"
    assert result.message == "completed with Air post-processing"
    assert Path(result.output_path).exists()

def test_energy_tension_automation_postprocesses_fixture_render(monkeypatch, tmp_path):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture")
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.automation.energy = [EnvelopePoint(ticks=0, value=1.0)]
    track.automation.tension = [EnvelopePoint(ticks=0, value=1.0)]
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == "completed"
    assert result.message == "completed with Energy/Tension post-processing"
    assert Path(result.output_path).exists()

def test_falsetto_automation_postprocesses_fixture_render(monkeypatch, tmp_path):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture")
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.automation.falsetto = [EnvelopePoint(ticks=0, value=1.0)]
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == "completed"
    assert result.message == "completed with Falsetto post-processing"
    assert Path(result.output_path).exists()


def test_breath_event_postprocesses_fixture_render_with_real_reference_donor(monkeypatch, tmp_path):
    import soundfile as sf

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    reference = np.zeros(sr * 2, dtype=np.float32)
    rng = np.random.default_rng(11)
    reference[int(0.15 * sr):int(0.75 * sr)] = rng.normal(0.0, 0.08, int(0.60 * sr)).astype(np.float32)
    reference_path = tmp_path / "reference.wav"
    sf.write(reference_path, reference, sr)

    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture")
    track = project.add_track(Track(name="Lead"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.breaths.append(Breath(start_ticks=480, duration_ticks=240))
    track.reference_voice_path = str(reference_path)
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == "completed"
    assert result.message == "completed with 1 real-donor breath overlay(s)"
    audio, out_sr = read_audio(Path(result.output_path))
    # The fixture note occupies 0-0.5s; the authored breath begins exactly after it.
    breath_region = audio[int(0.56 * out_sr):int(0.70 * out_sr), 0]
    note_region = audio[int(0.10 * out_sr):int(0.40 * out_sr), 0]
    breath_rms = float(np.sqrt(np.mean(breath_region**2)))
    assert breath_rms > 0.004
    assert breath_rms < float(np.sqrt(np.mean(note_region**2)))

def test_acestep_extract_stem_contract():
    source = Path("bdf_studio/engines/acestep.py").read_text(encoding="utf-8")
    extract_fn = source.split("def extract_stem", 1)[1].split("def cover_generate", 1)[0]
    assert '"task_type": "extract"' in extract_fn
    assert '"extract_track": track' in extract_fn
    assert '"caption"' not in extract_fn
    assert 'Extract the " + track.upper() + " track from the audio:' in extract_fn


def test_extract_stem_generates_isolated_aligned_track(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    t = np.arange(sr * 2) / sr
    source = tmp_path / "song.wav"
    sf.write(source, 0.1 * np.sin(2 * np.pi * 220 * t), sr)
    store = ProjectStore(tmp_path / "projects")
    project = store.create("extract-stem")
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.EXTRACT_STEM, source_audio=str(source), music_track=" Vocals ")
    result = asyncio.run(service.run_music_generation(job.id, str(source), ""))
    assert result.status == "completed"
    updated = store.get(project.id)
    lanes = [track for track in updated.tracks if track.name == "Extracted Vocals"]
    assert len(lanes) == 1
    assert lanes[0].type == TrackType.AUDIO
    assert len(lanes[0].clips) == 1
    clip = lanes[0].clips[0]
    assert clip.label == "Vocals stem"
    assert clip.start_ticks == 0
    assert clip.duration_ticks == updated.seconds_to_ticks(2.0)
    audio, out_sr = read_audio(Path(clip.path))
    assert out_sr == sr
    assert float(np.max(np.abs(audio))) > 0.01
    with pytest.raises(ValueError, match="unsupported ACE-Step extraction track"):
        service.create_job(project.id, RenderMode.EXTRACT_STEM, source_audio=str(source), music_track="kazoo")


def test_extracted_stem_inherits_rebased_bpm_beats_but_not_warp(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    t = np.arange(sr * 4) / sr
    source = tmp_path / "song.wav"
    sf.write(source, 0.1 * np.sin(2 * np.pi * 220 * t), sr)
    store = ProjectStore(tmp_path / "projects")
    project = store.create("extract-stem-inherit")
    track = project.add_track(Track(name="Song", type=TrackType.AUDIO))
    source_clip = AudioClip(path=str(source), start_ticks=960, duration_ticks=1920, offset_ticks=960)
    source_clip.analyzed_bpm = 123.456
    source_clip.beat_times = [0.2, 1.2, 2.2, 3.2]
    source_clip.downbeat_times = [1.2, 3.2]
    source_clip.warp_active = True
    track.clips.append(source_clip)
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.EXTRACT_STEM, source_audio=str(source), clip_id=source_clip.id, music_track="drums")
    result = asyncio.run(service.run_music_generation(job.id, str(source), ""))
    assert result.status == "completed"
    updated = store.get(project.id)
    generated = next(track.clips[0] for track in updated.tracks if track.name == "Extracted Drums")
    assert generated.analyzed_bpm == 123.456
    assert generated.beat_times == [0.2, 1.2]
    assert generated.downbeat_times == [0.2]
    assert generated.warp_active is False
    assert generated.warp_markers == []
    assert generated.warp_source is None



def test_acestep_repaint_conditioning_contract():
    source = Path("bdf_studio/engines/acestep.py").read_text(encoding="utf-8")
    repaint_fn = source.split("def repaint", 1)[1].split("def text_to_music", 1)[0]
    assert '"task_type": "repaint"' in repaint_fn
    assert '"repaint_mode": "balanced"' in repaint_fn
    assert '"repaint_strength": round(strength, 3)' in repaint_fn
    assert '"instrumental": not bool(lyric_text)' in repaint_fn
    assert '"lyrics": lyric_text or "[Instrumental]"' in repaint_fn

def test_acestep_cover_contract():
    source = Path("bdf_studio/engines/acestep.py").read_text(encoding="utf-8")
    cover_fn = source.split("def cover_generate", 1)[1].split("def repaint", 1)[0]
    assert '"task_type": "cover"' in cover_fn
    assert '"audio_cover_strength": round(strength, 3)' in cover_fn
    assert '"cover_noise_strength": round(noise_strength, 3)' in cover_fn
    assert '"instrumental": not bool(lyric_text)' in cover_fn
    assert '"lyrics": lyric_text or "[Instrumental]"' in cover_fn
    assert '"src_audio": str(source_audio)' in cover_fn


def test_mcp_cover_and_music_enhance_conditioning_contract():
    import inspect

    import bdf_studio.mcp_server as mcp_module

    cover_parameters = inspect.signature(mcp_module.cover_generate).parameters
    assert "lyrics" in cover_parameters
    enhance_parameters = inspect.signature(mcp_module.music_enhance).parameters
    assert {"start_s", "end_s", "caption", "lyrics", "consistency"}.issubset(set(enhance_parameters))
    layer_parameters = inspect.signature(mcp_module.instrument_layer).parameters
    assert {"music_track", "caption", "lyrics", "start_s", "end_s"}.issubset(set(layer_parameters))


def test_cover_generates_full_length_aligned_lane(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    t = np.arange(sr * 2) / sr
    source = tmp_path / "song.wav"
    sf.write(source, 0.1 * np.sin(2 * np.pi * 220 * t), sr)
    store = ProjectStore(tmp_path / "projects")
    project = store.create("cover")
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.COVER, source_audio=str(source), caption="dark cinematic synthwave cover", cover_strength=0.35)
    assert job.cover_strength == 0.35
    result = asyncio.run(service.run_music_generation(job.id, str(source), job.caption))
    assert result.status == "completed"
    updated = store.get(project.id)
    lanes = [track for track in updated.tracks if track.name == "ACE-Step Cover"]
    assert len(lanes) == 1
    assert lanes[0].type == TrackType.AUDIO
    assert len(lanes[0].clips) == 1
    clip = lanes[0].clips[0]
    assert clip.label == "ACE-Step cover"
    assert clip.start_ticks == 0
    assert clip.duration_ticks == updated.seconds_to_ticks(2.0)
    audio, out_sr = read_audio(Path(clip.path))
    assert out_sr == sr
    assert float(np.max(np.abs(audio))) > 0.01
    with pytest.raises(ValueError, match="between 0.0 and 1.0"):
        service.create_job(project.id, RenderMode.COVER, source_audio=str(source), caption="x", cover_strength=1.2)
    with pytest.raises(ValueError, match="non-empty target-style caption"):
        service.create_job(project.id, RenderMode.COVER, source_audio=str(source), caption=" ")


def test_svc_conversion_is_added_to_arrangement_with_provenance(monkeypatch, tmp_path):
    import soundfile as sf

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    t = np.arange(sr) / sr
    source = tmp_path / "take_one.wav"
    reference = tmp_path / "voice_reference.wav"
    sf.write(source, 0.2 * np.sin(2 * np.pi * 220 * t), sr)
    sf.write(reference, 0.1 * np.sin(2 * np.pi * 180 * t), sr)

    store = ProjectStore(tmp_path / "projects")
    project = store.create("svc-arrangement")
    vocal = project.add_track(Track(name="Lead"))
    vocal.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    store.save(project)
    monkeypatch.setattr(
        "bdf_studio.importers.audio.transcribe_lyric_words",
        lambda _path: ([{"text": "你", "start": 0.1, "end": 0.4}, {"text": "好", "start": 0.45, "end": 0.8}], "zh"),
    )
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(
        project.id,
        RenderMode.SVC,
        source_audio=str(source),
        reference_voice=str(reference),
    )
    result = asyncio.run(service.run_svc(job.id, str(source), str(reference)))

    assert result.status == RenderJobStatus.COMPLETED
    assert "added to arrangement" in result.message
    updated = store.get(project.id)
    conversion_tracks = [track for track in updated.tracks if track.name == "SVC — take_one"]
    assert len(conversion_tracks) == 1
    conversion = conversion_tracks[0]
    assert conversion.type.value == "audio"
    assert len(conversion.clips) == 1
    clip = conversion.clips[0]
    assert clip.path == result.output_path
    assert clip.start_ticks == 0
    assert clip.duration_ticks == updated.seconds_to_ticks(1.0)
    assert clip.label == "SVC: take_one"
    assert [(word.text, word.start, word.end) for word in clip.transcribed_lyrics] == [("你", 0.1, 0.4), ("好", 0.45, 0.8)]
    assert conversion.render_path == result.output_path
    provenance = updated.metadata["svc_conversions"][-1]
    assert provenance["job_id"] == job.id
    assert provenance["track_id"] == conversion.id
    assert provenance["source_audio"] == str(source)
    assert provenance["reference_voice"] == str(reference)
    assert provenance["lyric_language"] == "zh"
    assert provenance["lyric_word_count"] == 2
    assert provenance["lyric_transcription_error"] is None
    assert Path(result.diagnostic_path).exists()

    recovered = asyncio.run(service.run_svc(job.id, str(source), str(reference)))
    assert recovered.status == RenderJobStatus.COMPLETED
    assert "adopted existing recovered arrangement" in recovered.message
    recovered_project = store.get(project.id)
    assert len([track for track in recovered_project.tracks if track.name == "SVC — take_one"]) == 1
    assert len([track for track in recovered_project.tracks if track.name == "SVC score — take_one"]) <= 1
    assert sum(1 for track in recovered_project.tracks for item in track.clips if item.created_by_job_id == job.id) == 1
    assert len([item for item in recovered_project.metadata["svc_conversions"] if item["job_id"] == job.id]) == 1

    Path(recovered.output_path).unlink()
    regenerated = asyncio.run(service.run_svc(job.id, str(source), str(reference)))
    assert regenerated.status == RenderJobStatus.COMPLETED
    regenerated_project = store.get(project.id)
    assert len([track for track in regenerated_project.tracks if track.name == "SVC — take_one"]) == 1
    assert sum(1 for track in regenerated_project.tracks for item in track.clips if item.created_by_job_id == job.id) == 1
    assert len([item for item in regenerated_project.metadata["svc_conversions"] if item["job_id"] == job.id]) == 1

    second = service.create_job(
        project.id,
        RenderMode.SVC,
        source_audio=str(source),
        reference_voice=str(reference),
    )
    asyncio.run(service.run_svc(second.id, str(source), str(reference)))
    updated = store.get(project.id)
    assert len([track for track in updated.tracks if track.name == "SVC — take_one"]) == 2


def test_svc_transcription_failure_is_explicit_but_does_not_invent_lyrics(monkeypatch, tmp_path):
    import soundfile as sf

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    audio = np.zeros(sr, dtype=np.float32)
    source = tmp_path / "source.wav"
    reference = tmp_path / "reference.wav"
    sf.write(source, audio, sr)
    sf.write(reference, audio, sr)
    store = ProjectStore(tmp_path / "projects")
    project = store.create("svc-asr-failure")
    store.save(project)
    monkeypatch.setattr(
        "bdf_studio.importers.audio.transcribe_lyric_words",
        lambda _path: (_ for _ in ()).throw(RuntimeError("ASR unavailable")),
    )
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVC, source_audio=str(source), reference_voice=str(reference))
    result = asyncio.run(service.run_svc(job.id, str(source), str(reference)))
    assert result.status == RenderJobStatus.COMPLETED
    conversion = store.get(project.id).tracks[-1]
    assert conversion.clips[0].transcribed_lyrics == []
    provenance = store.get(project.id).metadata["svc_conversions"][-1]
    assert provenance["lyric_word_count"] == 0
    assert "ASR unavailable" in provenance["lyric_transcription_error"]

def test_fixture_stem_separation_adds_dry_wet_tracks_with_provenance(monkeypatch, tmp_path):
    import soundfile as sf

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    t = np.arange(sr) / sr
    source = tmp_path / "mixed_song.wav"
    sf.write(source, 0.1 * np.sin(2 * np.pi * 220 * t) + 0.1 * np.sin(2 * np.pi * 1200 * t), sr)

    store = ProjectStore(tmp_path / "projects")
    project = store.create("separation")
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SEPARATE, source_audio=str(source))
    result = asyncio.run(service.run_separation(job.id, str(source)))

    assert result.status == RenderJobStatus.COMPLETED
    assert "separated vocal/instrumental" in result.message
    updated = store.get(project.id)
    vocal_tracks = [track for track in updated.tracks if track.name == "Separated vocal — mixed_song"]
    instrumental_tracks = [track for track in updated.tracks if track.name == "Separated instrumental — mixed_song"]
    assert len(vocal_tracks) == len(instrumental_tracks) == 1
    vocal_clip = vocal_tracks[0].clips[0]
    instrumental_clip = instrumental_tracks[0].clips[0]
    assert vocal_clip.path == result.output_path
    assert vocal_clip.duration_ticks == updated.seconds_to_ticks(1.0)
    assert instrumental_clip.duration_ticks == vocal_clip.duration_ticks
    assert Path(instrumental_clip.path).exists()
    provenance = updated.metadata["stem_separations"][-1]
    assert provenance["job_id"] == job.id
    assert provenance["vocal_track_id"] == vocal_tracks[0].id
    assert provenance["accompaniment_track_id"] == instrumental_tracks[0].id
    assert provenance["engine"] == "explicit CI separation fixture"
    assert Path(result.diagnostic_path).exists()

    recovered = asyncio.run(service.run_separation(job.id, str(source)))
    assert recovered.status == RenderJobStatus.COMPLETED
    assert "adopted existing recovered separated tracks" in recovered.message
    recovered_project = store.get(project.id)
    assert len([track for track in recovered_project.tracks if track.name == "Separated vocal — mixed_song"]) == 1
    assert len([track for track in recovered_project.tracks if track.name == "Separated instrumental — mixed_song"]) == 1
    assert sum(1 for track in recovered_project.tracks for item in track.clips if item.created_by_job_id == job.id) == 2
    assert len([item for item in recovered_project.metadata["stem_separations"] if item["job_id"] == job.id]) == 1

    Path(recovered.output_path).unlink(missing_ok=True)
    Path(instrumental_clip.path).unlink(missing_ok=True)
    regenerated = asyncio.run(service.run_separation(job.id, str(source)))
    assert regenerated.status == RenderJobStatus.COMPLETED
    regenerated_project = store.get(project.id)
    assert len([track for track in regenerated_project.tracks if track.name == "Separated vocal — mixed_song"]) == 1
    assert len([track for track in regenerated_project.tracks if track.name == "Separated instrumental — mixed_song"]) == 1
    assert sum(1 for track in regenerated_project.tracks for item in track.clips if item.created_by_job_id == job.id) == 2
    assert len([item for item in regenerated_project.metadata["stem_separations"] if item["job_id"] == job.id]) == 1

    vocal_audio, vocal_sr = read_audio(Path(vocal_clip.path))
    instrumental_audio, instrumental_sr = read_audio(Path(instrumental_clip.path))
    assert vocal_sr == instrumental_sr == sr
    vocal_array = np.asarray(vocal_audio)
    instrumental_array = np.asarray(instrumental_audio)
    assert float(np.max(np.abs(vocal_array))) > 0.01
    assert float(np.max(np.abs(instrumental_array))) > 0.01



def test_acestep_bootstrap_syncs_checkpoint_model_code(tmp_path):
    from bdf_studio.engines.downloader import sync_acestep_model_code

    repo = tmp_path / "ace"
    for variant, checkpoint in [("base", "acestep-v15-base"), ("turbo", "acestep-v15-turbo")]:
        source = repo / "acestep/models" / variant
        target = repo / "checkpoints" / checkpoint
        source.mkdir(parents=True)
        target.mkdir(parents=True)
        (source / "modeling.py").write_text("correct = True\n")
        (source / "__init__.py").write_text("skip = True\n")
        (target / "modeling.py").write_text("correct = False\n")
    synced = sync_acestep_model_code(repo)
    assert sorted(synced) == ["acestep-v15-base/modeling.py", "acestep-v15-turbo/modeling.py"]
    assert (repo / "checkpoints/acestep-v15-base/modeling.py").read_text(encoding="utf-8") == "correct = True\n"
    assert not (repo / "checkpoints/acestep-v15-base/__init__.py").exists()


def test_repaint_replacement_preserves_creation_and_records_update_provenance(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("repaint-provenance")
    source = tmp_path / "source.wav"
    sf.write(str(source), np.zeros(24000, dtype=np.float32), 24000)
    accompaniment = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT))
    accompaniment.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=480, created_by_job_id="job_original"))
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.REPAINT, source_audio=str(source), start_s=0.0, end_s=0.5)
    result = asyncio.run(service.run_music_generation(job.id, str(source), "", 0.0, 0.5))

    assert result.status == "completed"
    updated = store.get(project.id).tracks[-1].clips[0]
    assert updated.created_by_job_id == "job_original"
    assert updated.updated_by_job_id == job.id
    assert updated.path.replace("\\", "/").endswith(f"{job.id}/accompaniment.wav")


def test_repaint_maps_arrangement_selection_into_source_file_time_and_preserves_clip(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("repaint-source-mapping")
    project.bpm = 120
    source = tmp_path / "trimmed-source.wav"
    sf.write(str(source), np.zeros(24000 * 3, dtype=np.float32), 24000)
    accompaniment = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT))
    clip = AudioClip(
        path=str(source),
        start_ticks=960,
        duration_ticks=1920,
        offset_ticks=480,
        fade_in_ticks=24,
        fade_out_ticks=36,
        gain_db=-3.0,
        created_by_job_id="job_original",
    )
    accompaniment.clips.append(clip)
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    # At 120 BPM the clip occupies 1-3s on the arrangement. The selected 1.25-2.25s
    # visible range maps 0.25-1.25s into the clip, plus its 0.5s source offset.
    job = service.create_job(project.id, RenderMode.REPAINT, source_audio=str(source), start_s=1.25, end_s=2.25, clip_id=clip.id)
    assert job.clip_id == clip.id
    assert job.source_start_s == pytest.approx(0.75)
    assert job.source_end_s == pytest.approx(1.75)

    result = asyncio.run(service.run_music_generation(job.id, str(source), "", 1.25, 2.25))
    assert result.status == "completed"
    output, sr = sf.read(result.output_path)
    assert sr == 24000
    assert np.max(np.abs(output[: int(0.74 * sr)])) == 0
    assert np.max(np.abs(output[int(0.8 * sr): int(1.7 * sr)])) > 0.05
    assert np.max(np.abs(output[int(1.76 * sr):])) == 0

    updated = store.get(project.id).tracks[-1].clips[0]
    assert updated.created_by_job_id == "job_original"
    assert updated.updated_by_job_id == job.id
    assert updated.path.replace("\\", "/").endswith(f"{job.id}/accompaniment.wav")
    assert updated.start_ticks == 960
    assert updated.duration_ticks == 1920
    assert updated.offset_ticks == 480
    assert updated.fade_in_ticks == 24
    assert updated.fade_out_ticks == 36
    assert updated.gain_db == pytest.approx(-3.0)


def test_repaint_requires_intersecting_arrangement_clip_and_honors_explicit_clip_id(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("repaint-targeting")
    source = tmp_path / "shared-source.wav"
    sf.write(str(source), np.zeros(24000 * 2, dtype=np.float32), 24000)
    accompaniment = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT))
    first = AudioClip(path=str(source), start_ticks=0, duration_ticks=960)
    second = AudioClip(path=str(source), start_ticks=960, duration_ticks=960)
    accompaniment.clips.extend([first, second])
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    with pytest.raises(ValueError, match="does not intersect"):
        service.create_job(project.id, RenderMode.REPAINT, source_audio=str(source), start_s=5.0, end_s=6.0)
    job = service.create_job(project.id, RenderMode.REPAINT, source_audio=str(source), start_s=1.25, end_s=1.75, clip_id=second.id)
    assert job.clip_id == second.id
    assert job.source_start_s == pytest.approx(0.25)
    assert job.source_end_s == pytest.approx(0.75)



def test_repaint_lyrics_and_consistency_are_persistent_engine_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("repaint-conditioning")
    source = tmp_path / "repaint-source.wav"
    sf.write(str(source), np.zeros(24000 * 2, dtype=np.float32), 24000)
    accompaniment = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT))
    accompaniment.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=1920))
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    recorder = RecordingMusicEngine()
    service.music_engine = recorder
    job = service.create_job(
        project.id,
        RenderMode.REPAINT,
        source_audio=str(source),
        caption="brighter cinematic repaint",
        lyrics="carry the light home",
        start_s=0.25,
        end_s=0.75,
        repaint_strength=0.25,
    )
    assert job.lyrics == "carry the light home"
    assert job.repaint_strength == pytest.approx(0.25)

    conservative = service.create_job(project.id, RenderMode.REPAINT, source_audio=str(source), start_s=0.25, end_s=0.75, repaint_strength=1.0)
    result = asyncio.run(service.run_music_generation(job.id, str(source), "brighter cinematic repaint", 0.25, 0.75))
    assert result.status == "completed"
    assert recorder.repaint_calls[0] == {"lyrics": "carry the light home", "strength": 0.25, "start": 0.25, "end": 0.75}
    output, sr = sf.read(result.output_path)
    assert np.max(np.abs(output[int(0.3 * sr):int(0.7 * sr)])) > 0.05

    conservative_result = asyncio.run(service.run_music_generation(conservative.id, str(source), "", 0.25, 0.75))
    conservative_output, _ = sf.read(conservative_result.output_path)
    assert np.max(np.abs(conservative_output)) == 0

    with pytest.raises(ValueError, match="repaint strength must be between"):
        service.create_job(project.id, RenderMode.REPAINT, source_audio=str(source), start_s=0.0, end_s=0.5, repaint_strength=1.01)
    with pytest.raises(ValueError, match="repaint strength must be between"):
        service.create_job(project.id, RenderMode.REPAINT, source_audio=str(source), start_s=0.0, end_s=0.5, repaint_strength=float("nan"))
    with pytest.raises(ValueError, match="at most 4096 characters"):
        service.create_job(project.id, RenderMode.REPAINT, source_audio=str(source), start_s=0.0, end_s=0.5, lyrics="x" * 4097)
    with pytest.raises(ValueError, match="repaint_strength applies only"):
        service.create_job(project.id, RenderMode.COVER, source_audio=str(source), caption="cover", repaint_strength=0.5)
    with pytest.raises(ValueError, match="lyrics apply only"):
        service.create_job(project.id, RenderMode.SVC, source_audio=str(source), reference_voice="reference.wav", lyrics="unsupported here")

    cli_project = store.create("repaint-conditioning-cli")
    cli_track = cli_project.add_track(Track(name="CLI BGM", type=TrackType.ACCOMPANIMENT))
    cli_track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=1920))
    store.save(cli_project)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    cli = subprocess.run(
        [
            sys.executable, "-m", "bdf_studio.cli", "repaint", cli_project.id, str(source),
            "--start", "0.5", "--end", "1.0", "--caption", "focused repaint",
            "--lyrics", "small lyric", "--repaint-strength", "0.75",
        ],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    cli_job = json.loads(cli.stdout)
    assert cli_job["lyrics"] == "small lyric"
    assert cli_job["repaint_strength"] == pytest.approx(0.75)
    assert cli_job["source_start_s"] == pytest.approx(0.5)
    assert cli_job["source_end_s"] == pytest.approx(1.0)


class RecordingMusicEngine(FixtureMusicEngine):
    def __init__(self):
        self.vocal_calls = []
        self.layer_calls = []
        self.repaint_calls = []
        self.cover_calls = []

    def vocal_to_bgm(self, vocal_audio: Path, output_path: Path, caption: str, duration: float, bpm: float, cancellation=None, progress=None, track_classes=None) -> Path:
        self.vocal_calls.append({"source": Path(vocal_audio), "duration": duration, "bpm": bpm, "track_classes": list(track_classes or [])})
        return super().vocal_to_bgm(vocal_audio, output_path, caption, duration, bpm, cancellation=cancellation, progress=progress, track_classes=track_classes)

    def instrument_layer(self, source_audio: Path, output_path: Path, track_name: str, caption: str, duration: float, bpm: float, lyrics: str = "", custom_instrument: str | None = None, repaint_start_s: float | None = None, repaint_end_s: float | None = None, cancellation=None, progress=None) -> Path:
        self.layer_calls.append({"source": Path(source_audio), "track": track_name, "duration": duration, "bpm": bpm, "lyrics": lyrics, "custom_instrument": custom_instrument, "repaint_start_s": repaint_start_s, "repaint_end_s": repaint_end_s})
        return super().instrument_layer(source_audio, output_path, track_name, caption, duration, bpm, lyrics=lyrics, custom_instrument=custom_instrument, repaint_start_s=repaint_start_s, repaint_end_s=repaint_end_s, cancellation=cancellation, progress=progress)

    def repaint(self, source_audio: Path, output_path: Path, start_s: float, end_s: float, caption: str, lyrics: str = "", repaint_strength: float = 0.5, cancellation=None, progress=None) -> Path:
        self.repaint_calls.append({"lyrics": lyrics, "strength": repaint_strength, "start": start_s, "end": end_s})
        return super().repaint(source_audio, output_path, start_s, end_s, caption, lyrics, repaint_strength, cancellation=cancellation, progress=progress)

    def cover_generate(self, source_audio: Path, output_path: Path, caption: str, cover_strength: float, lyrics: str = "", cover_noise_strength: float = 0.0, bpm: int | None = None, keyscale: str = "", cancellation=None, progress=None) -> Path:
        self.cover_calls.append({"lyrics": lyrics, "strength": cover_strength, "noise_strength": cover_noise_strength, "caption": caption, "bpm": bpm, "keyscale": keyscale})
        return super().cover_generate(source_audio, output_path, caption, cover_strength, lyrics, cover_noise_strength, bpm=bpm, keyscale=keyscale, cancellation=cancellation, progress=progress)


def test_instrument_layer_generates_isolated_project_aligned_track(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("lego-layer")
    source = tmp_path / "source.wav"
    sf.write(str(source), np.zeros(24000 * 2, dtype=np.float32), 24000)
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    recorder = RecordingMusicEngine()
    service.music_engine = recorder
    job = service.create_job(project.id, RenderMode.INSTRUMENT_LAYER, source_audio=str(source), caption="bright strings", music_track=" Strings ")
    assert job.music_track == "strings"
    result = asyncio.run(service.run_music_generation(job.id, str(source), "bright strings"))

    assert result.status == "completed"
    assert recorder.layer_calls[0]["track"] == "strings"
    assert recorder.layer_calls[0]["duration"] == pytest.approx(2.0)
    updated = store.get(project.id)
    layer_track = updated.tracks[-1]
    assert layer_track.type == TrackType.ACCOMPANIMENT
    assert layer_track.name == "ACE-Step Strings"
    assert layer_track.created_by_job_id == job.id
    clip = layer_track.clips[0]
    assert clip.start_ticks == 0
    assert clip.duration_ticks == 1920
    assert clip.label == "Strings layer"
    assert clip.created_by_job_id == job.id

    with pytest.raises(ValueError, match="vocal layer generation requires lyrics"):
        service.create_job(project.id, RenderMode.INSTRUMENT_LAYER, source_audio=str(source), music_track="vocals")
    with pytest.raises(ValueError, match="lyrics apply only to vocals/backing_vocals"):
        service.create_job(project.id, RenderMode.INSTRUMENT_LAYER, source_audio=str(source), music_track="drums", lyrics="words")
    with pytest.raises(ValueError, match="unsupported ACE-Step instrument layer"):
        service.create_job(project.id, RenderMode.INSTRUMENT_LAYER, source_audio=str(source), music_track="kazoo")
    with pytest.raises(ValueError, match="music_track applies only"):
        service.create_job(project.id, RenderMode.VOCAL2BGM, source_audio=str(source), music_track="drums")

    # Re-running a recovered job after integration must reuse the job-created lane/clip.
    recovered = asyncio.run(service.run_music_generation(job.id, str(source), "bright strings"))
    assert recovered.status == "completed"
    recovered_project = store.get(project.id)
    assert sum(1 for track in recovered_project.tracks if track.name == "ACE-Step Strings") == 1
    assert sum(1 for track in recovered_project.tracks for item in track.clips if item.created_by_job_id == job.id) == 1
    assert len(recorder.layer_calls) == 1
    assert "adopted existing recovered output" in recovered.message

    Path(recovered.output_path).unlink()
    regenerated = asyncio.run(service.run_music_generation(job.id, str(source), "bright strings"))
    assert regenerated.status == "completed"
    assert len(recorder.layer_calls) == 2
    regenerated_project = store.get(project.id)
    assert sum(1 for track in regenerated_project.tracks if track.name == "ACE-Step Strings") == 1
    assert sum(1 for track in regenerated_project.tracks for item in track.clips if item.created_by_job_id == job.id) == 1

    vocal_job = service.create_job(project.id, RenderMode.INSTRUMENT_LAYER, source_audio=str(source), caption="airy backing vocals", music_track="backing_vocals", lyrics="啦啦啦")
    assert vocal_job.lyrics == "啦啦啦"
    vocal_result = asyncio.run(service.run_music_generation(vocal_job.id, str(source), "airy backing vocals"))
    assert vocal_result.status == "completed"
    assert recorder.layer_calls[-1]["track"] == "backing_vocals"
    assert recorder.layer_calls[-1]["lyrics"] == "啦啦啦"


def test_time_selection_instrument_layer_maps_source_and_arrangement_position(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("selection-layer")
    source = tmp_path / "source.wav"
    sf.write(str(source), np.zeros(24000 * 4, dtype=np.float32), 24000)
    source_track = project.add_track(Track(name="Source", type=TrackType.ACCOMPANIMENT))
    source_clip = AudioClip(path=str(source), start_ticks=480, duration_ticks=3840, label="Source clip")
    source_track.clips.append(source_clip)
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    recorder = RecordingMusicEngine()
    service.music_engine = recorder
    job = service.create_job(
        project.id,
        RenderMode.INSTRUMENT_LAYER,
        source_audio=str(source),
        caption="bright strings",
        music_track="strings",
        start_s=1.0,
        end_s=2.0,
    )
    assert job.clip_id == source_clip.id
    assert job.source_start_s == pytest.approx(0.5)
    assert job.source_end_s == pytest.approx(1.5)
    assert job.arrangement_start_ticks == 960

    result = asyncio.run(service.run_music_generation(job.id, str(source), "bright strings"))
    assert result.status == "completed"
    assert recorder.layer_calls[0]["duration"] == pytest.approx(1.0)
    updated = store.get(project.id)
    layer_track = next(track for track in updated.tracks if track.created_by_job_id == job.id)
    generated = layer_track.clips[0]
    assert generated.start_ticks == 960
    assert generated.duration_ticks == 960
    assert generated.label == "Strings layer"

    with pytest.raises(ValueError, match="must lie inside the source arrangement clip"):
        service.create_job(project.id, RenderMode.INSTRUMENT_LAYER, source_audio=str(source), music_track="strings", start_s=0.0, end_s=2.0)
    with pytest.raises(ValueError, match="end must be greater than start"):
        service.create_job(project.id, RenderMode.INSTRUMENT_LAYER, source_audio=str(source), music_track="strings", start_s=2.0, end_s=1.0)
    with pytest.raises(ValueError, match="requires both start_s and end_s"):
        service.create_job(project.id, RenderMode.INSTRUMENT_LAYER, source_audio=str(source), music_track="strings", start_s=1.0)
    with pytest.raises(ValueError, match="requires both start_s and end_s"):
        service.create_job(project.id, RenderMode.INSTRUMENT_LAYER, source_audio=str(source), music_track="strings", end_s=1.0)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    cli = subprocess.run(
        [
            sys.executable, "-m", "bdf_studio.cli", "instrument-layer", project.id,
            "--source-audio", str(source), "--music-track", "bass",
            "--start-s", "1.25", "--end-s", "1.75",
        ],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    cli_job = json.loads(cli.stdout)
    assert cli_job["start_s"] == pytest.approx(1.25)
    assert cli_job["end_s"] == pytest.approx(1.75)
    assert cli_job["source_start_s"] == pytest.approx(0.75)
    assert cli_job["source_end_s"] == pytest.approx(1.25)
    cli_project = store.get(project.id)
    cli_layer = next(clip for track in cli_project.tracks for clip in track.clips if clip.created_by_job_id == cli_job["id"])
    assert cli_layer.start_ticks == 1200
    assert cli_layer.duration_ticks == 480

    vocal_cli = subprocess.run(
        [
            sys.executable, "-m", "bdf_studio.cli", "instrument-layer", project.id,
            "--source-audio", str(source), "--music-track", "backing_vocals",
            "--lyrics", "啦啦啦",
        ],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert vocal_cli.returncode == 0, vocal_cli.stderr + vocal_cli.stdout
    vocal_cli_job = json.loads(vocal_cli.stdout)
    assert vocal_cli_job["music_track"] == "backing_vocals"
    assert vocal_cli_job["lyrics"] == "啦啦啦"

    invalid_vocal_cli = subprocess.run(
        [
            sys.executable, "-m", "bdf_studio.cli", "instrument-layer", project.id,
            "--source-audio", str(source), "--music-track", "backing_vocals",
        ],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert invalid_vocal_cli.returncode != 0
    assert "vocal layer generation requires lyrics" in invalid_vocal_cli.stderr + invalid_vocal_cli.stdout



def test_music_enhancement_master_range_input_is_exact_without_loudness_normalization(tmp_path):
    source = tmp_path / "master-source.wav"
    sr = 48000
    t = np.arange(sr * 3) / sr
    samples = (0.2 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
    sf.write(str(source), samples, sr)

    project = Project(title="exact master input", ppq=480)
    track = project.add_track(Track(name="Exact", type=TrackType.ACCOMPANIMENT, volume=0.8))
    track.clips.append(AudioClip(path=str(source), start_ticks=480, duration_ticks=1440, offset_ticks=240))
    muted = project.add_track(Track(name="Muted", type=TrackType.ACCOMPANIMENT, volume=2.0, mute=True))
    loud = tmp_path / "loud.wav"
    sf.write(str(loud), np.ones(sr, dtype=np.float32), sr)
    muted.clips.append(AudioClip(path=str(loud), start_ticks=0, duration_ticks=1920))
    project.metadata["master_volume"] = 0.5

    output = tmp_path / "range.wav"
    render_master_range_input(project, output, 720, 1200, sample_rate=sr)
    rendered, rendered_sr = sf.read(output, always_2d=True)
    assert rendered_sr == sr
    assert len(rendered) == sr // 2
    source_segment = samples[int(0.5 * sr):int(1.0 * sr)]
    expected = source_segment * 0.8 * 0.5 * (0.5 ** 0.5)
    np.testing.assert_allclose(rendered[:, 0], expected, atol=2e-4)
    np.testing.assert_allclose(rendered[:, 1], expected, atol=2e-4)
    assert np.max(np.abs(rendered)) < 0.07

    hot_source = tmp_path / "hot-source.wav"
    sf.write(str(hot_source), (0.8 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32), sr)
    hot_project = Project(title="hot master input", ppq=480)
    for name in ("Hot A", "Hot B"):
        hot_track = hot_project.add_track(Track(name=name, type=TrackType.ACCOMPANIMENT, volume=1.0))
        hot_track.clips.append(AudioClip(path=str(hot_source), start_ticks=0, duration_ticks=1920))
    hot_output = tmp_path / "hot-range.wav"
    render_master_range_input(hot_project, hot_output, 0, 960, sample_rate=sr)
    hot_audio, _ = sf.read(hot_output, always_2d=True)
    assert float(np.max(np.abs(hot_audio))) <= 0.981
    assert float(np.max(np.abs(hot_audio))) > 0.9

    project.master_effects.append(EffectInstance(eq3=EQ3Settings(mid=EQ3Band(frequency_hz=1000, gain_db=-12.0, q=1.0))))
    effected = tmp_path / "range-effected.wav"
    render_master_range_input(project, effected, 720, 1200, sample_rate=sr)
    effected_audio, _ = sf.read(effected, always_2d=True)
    steady = slice(int(0.05 * sr), int(0.45 * sr))
    assert float(np.sqrt(np.mean(effected_audio[steady] ** 2))) < float(np.sqrt(np.mean(rendered[steady] ** 2))) * 0.8


def test_music_enhancement_master_selection_job_and_output(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("music-enhancer")
    source = tmp_path / "enhancer-source.wav"
    sr = 48000
    t = np.arange(sr * 4) / sr
    sf.write(str(source), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)
    accompaniment = project.add_track(Track(name="Source", type=TrackType.ACCOMPANIMENT))
    accompaniment.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=3840))
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    recorder = RecordingMusicEngine()
    service.music_engine = recorder
    job = service.create_music_enhancement_job(
        project.id,
        1.0,
        2.0,
        "orchestral cinematic enhancement",
        lyrics="shine through the night",
        consistency=0.4,
    )
    assert job.mode == RenderMode.MUSIC_ENHANCE
    assert job.arrangement_start_ticks == 960
    assert job.source_start_s == pytest.approx(0.0)
    assert job.source_end_s == pytest.approx(1.0)
    assert job.cover_strength == pytest.approx(0.4)
    assert job.lyrics == "shine through the night"
    assert service._can_recover(job)
    recovery = service.recovery_coro(job)
    assert asyncio.iscoroutine(recovery)
    recovery.close()
    reloaded_service = RenderService(store, tmp_path / "renders")
    reloaded_job = reloaded_service.jobs[job.id]
    assert reloaded_job.mode == RenderMode.MUSIC_ENHANCE
    assert reloaded_job.cover_strength == pytest.approx(0.4)
    assert reloaded_job.lyrics == "shine through the night"
    assert reloaded_service._can_recover(reloaded_job)
    mixture, mixture_sr = sf.read(job.source_audio, always_2d=True)
    assert mixture_sr == 48000
    assert len(mixture) == 48000
    assert np.max(np.abs(mixture)) > 0.1

    result = asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption, 1.0, 2.0))
    assert result.status == "completed"
    assert "uncommitted enhancement" in result.message
    assert recorder.cover_calls == [{"lyrics": "shine through the night", "strength": 1.0, "noise_strength": 0.4, "caption": "orchestral cinematic enhancement", "bpm": 120, "keyscale": ""}]
    updated = store.get(project.id)
    assert not any(track.created_by_job_id == job.id for track in updated.tracks), "enhancement completion must not mutate the arrangement"
    committed = service.commit_enhancement(job.id, "new_track")
    enhancer_track = committed["track"]
    assert enhancer_track.name == "Music Enhancer"
    generated = enhancer_track.clips[0]
    assert generated.start_ticks == 960
    assert generated.duration_ticks == 960
    assert generated.label == "Enhanced selection"
    output, output_sr = sf.read(result.output_path)
    assert output_sr == 48000
    assert len(output) == 48000
    assert np.max(np.abs(output)) > 0.01

    low_consistency = service.create_music_enhancement_job(project.id, 1.0, 2.0, "orchestral cinematic enhancement", lyrics="shine through the night", consistency=0.0)
    low_result = asyncio.run(service.run_music_generation(low_consistency.id, low_consistency.source_audio, low_consistency.caption, 1.0, 2.0))
    low_audio, _ = sf.read(low_result.output_path)
    mixture_mono = np.mean(mixture, axis=1)
    output_mono = np.mean(output, axis=1) if output.ndim > 1 else output
    low_mono = np.mean(low_audio, axis=1) if low_audio.ndim > 1 else low_audio
    assert np.mean(np.abs(output_mono - mixture_mono)) < np.mean(np.abs(low_mono - mixture_mono))

    zero_volume = store.create("zero-volume-enhancer")
    zero_track = zero_volume.add_track(Track(name="Zero", type=TrackType.ACCOMPANIMENT))
    zero_track.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=3840))
    zero_volume.metadata["master_volume"] = 0.0
    store.save(zero_volume)
    with pytest.raises(ValueError, match="no audible audio"):
        service.create_music_enhancement_job(zero_volume.id, 1.0, 2.0, "style")
    with pytest.raises(ValueError, match="finite seconds"):
        service.create_music_enhancement_job(project.id, float("nan"), 2.0, "style")
    with pytest.raises(ValueError, match="start must be nonnegative"):
        service.create_music_enhancement_job(project.id, -0.5, 2.0, "style")

    empty = store.create("empty-enhancer")
    store.save(empty)
    with pytest.raises(ValueError, match="no audible audio"):
        service.create_music_enhancement_job(empty.id, 0.0, 1.0, "style")
    with pytest.raises(ValueError, match="target-style caption"):
        service.create_music_enhancement_job(project.id, 2.0, 3.0, " ")
    with pytest.raises(ValueError, match="consistency must be between"):
        service.create_music_enhancement_job(project.id, 2.0, 3.0, "style", consistency=1.2)
    with pytest.raises(ValueError, match="at most 4096"):
        service.create_music_enhancement_job(project.id, 2.0, 3.0, "style", lyrics="x" * 4097)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    cli = subprocess.run(
        [
            sys.executable, "-m", "bdf_studio.cli", "music-enhance", project.id,
            "--start", "2.0", "--end", "2.5", "--caption", "brighter half second",
            "--lyrics", "tiny enhancement lyric", "--consistency", "0.65",
        ],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert cli.returncode == 0, cli.stderr + cli.stdout
    cli_job = json.loads(cli.stdout)
    assert cli_job["mode"] == "music_enhance"
    assert cli_job["arrangement_start_ticks"] == 1920
    assert cli_job["source_end_s"] == pytest.approx(0.5)
    assert cli_job["cover_strength"] == pytest.approx(0.65)
    assert cli_job["lyrics"] == "tiny enhancement lyric"
    cli_project = store.get(project.id)
    assert not any(clip.created_by_job_id == cli_job["id"] for track in cli_project.tracks for clip in track.clips), "CLI enhancement completion must stay uncommitted"
    commit_cli = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "commit-enhancement", cli_job["id"], "--placement", "new_track"],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert commit_cli.returncode == 0, commit_cli.stderr + commit_cli.stdout
    cli_project = store.get(project.id)
    cli_clip = next(clip for track in cli_project.tracks for clip in track.clips if clip.created_by_job_id == cli_job["id"])
    assert cli_clip.start_ticks == 1920
    assert cli_clip.duration_ticks == 480
    assert cli_clip.label == "Enhanced selection"


def test_vocal2bgm_uses_selected_vocal_render_and_measured_source_duration(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("project-aware-bgm")
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    render = tmp_path / "lead-render.wav"
    sf.write(str(render), np.zeros(24000 * 3, dtype=np.float32), 24000)
    track.render_path = str(render)
    track.render_fingerprint = vocal_render_input_hash(project, track)
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    recorder = RecordingMusicEngine()
    service.music_engine = recorder
    job = service.create_job(project.id, RenderMode.VOCAL2BGM, track.id, caption="test backing", music_track_classes=["strings", "drums", "backing_vocals"])
    assert job.source_audio == str(render)
    assert job.arrangement_start_ticks == 0
    result = asyncio.run(service.run_music_generation(job.id, None, "test backing"))

    assert result.status == "completed"
    assert recorder.vocal_calls[0]["duration"] == pytest.approx(3.0)
    assert recorder.vocal_calls[0]["track_classes"] == ["strings", "drums", "backing_vocals"]
    assert result.music_track_classes == ["strings", "drums", "backing_vocals"]
    generated = store.get(project.id).tracks[-1].clips[0]
    assert generated.start_ticks == 0
    assert generated.duration_ticks == 2880


def test_vocal2bgm_extracts_trimmed_clip_segment_and_follows_clip_position(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("clip-aware-bgm")
    project.bpm = 120
    source = tmp_path / "source.wav"
    sf.write(str(source), np.linspace(-0.2, 0.2, 24000 * 3, dtype=np.float32), 24000)
    audio_track = project.add_track(Track(name="Reference vocal", type=TrackType.AUDIO))
    clip = AudioClip(path=str(source), start_ticks=960, duration_ticks=1920, offset_ticks=480)
    audio_track.clips.append(clip)
    store.save(project)

    class MovingRecordingEngine(RecordingMusicEngine):
        def vocal_to_bgm(self, vocal_audio: Path, output_path: Path, caption: str, duration: float, bpm: float, cancellation=None, progress=None, track_classes=None) -> Path:
            current = store.get(project.id)
            current.tracks[-1].clips[0].start_ticks = 1440
            store.save(current)
            return super().vocal_to_bgm(vocal_audio, output_path, caption, duration, bpm, cancellation=cancellation, progress=progress, track_classes=track_classes)

    service = RenderService(store, tmp_path / "renders")
    recorder = MovingRecordingEngine()
    service.music_engine = recorder
    job = service.create_job(project.id, RenderMode.VOCAL2BGM, source_audio=str(source), clip_id=clip.id, caption="clip backing")
    assert job.source_start_s == pytest.approx(0.5)
    assert job.source_end_s == pytest.approx(2.5)
    assert job.arrangement_start_ticks == 960

    result = asyncio.run(service.run_music_generation(job.id, str(source), "clip backing"))
    assert result.status == "completed"
    call = recorder.vocal_calls[0]
    assert call["source"].name == "source_segment_excerpt.wav"
    assert call["duration"] == pytest.approx(2.0)
    excerpt, sr = sf.read(str(call["source"]))
    original, original_sr = sf.read(str(source))
    assert sr == original_sr == 24000
    assert len(excerpt) == 48000
    assert excerpt[0] == pytest.approx(original[12000], abs=2e-5)

    updated = store.get(project.id)
    generated = updated.tracks[-1].clips[-1]
    assert generated.start_ticks == 1440
    assert generated.duration_ticks == 1920


def test_vocal2bgm_rejects_ambiguous_duplicate_source_clips_without_clip_id(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("ambiguous-bgm")
    source = tmp_path / "source.wav"
    sf.write(str(source), np.zeros(24000, dtype=np.float32), 24000)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    track.clips.extend([
        AudioClip(path=str(source), start_ticks=0, duration_ticks=960),
        AudioClip(path=str(source), start_ticks=960, duration_ticks=960),
    ])
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    with pytest.raises(ValueError, match="clip_id"):
        service.create_job(project.id, RenderMode.VOCAL2BGM, source_audio=str(source))


def test_vocal2bgm_rejects_stale_selected_vocal_render(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("stale-bgm-input")
    track = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    render = tmp_path / "lead.wav"
    sf.write(str(render), np.zeros(24000, dtype=np.float32), 24000)
    track.render_path = str(render)
    track.render_fingerprint = "stale-or-legacy"
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    with pytest.raises(ValueError, match="stale"):
        service.create_job(project.id, RenderMode.VOCAL2BGM, track.id)


class RecordingVocalEngine(FixtureVocalEngine):
    def __init__(self):
        self.convert_calls = []

    def convert_voice(self, source_audio: Path, reference_voice: Path, output_path: Path, cancellation=None, progress=None, pitch_shift=0, auto_shift=False) -> Path:
        self.convert_calls.append({"source": Path(source_audio), "reference": Path(reference_voice), "pitch_shift": pitch_shift, "auto_shift": auto_shift})
        return super().convert_voice(source_audio, reference_voice, output_path, cancellation=cancellation, progress=progress, pitch_shift=pitch_shift, auto_shift=auto_shift)


def test_svc_extracts_trimmed_clip_segment_and_aligns_output_to_current_clip_position(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    source = tmp_path / "svc-source.wav"
    reference = tmp_path / "svc-reference.wav"
    sf.write(str(source), np.linspace(-0.2, 0.2, sr * 3, dtype=np.float32), sr)
    sf.write(str(reference), np.zeros(sr, dtype=np.float32), sr)
    store = ProjectStore(tmp_path / "projects")
    project = store.create("clip-aware-svc")
    project.bpm = 120
    audio_track = project.add_track(Track(name="Cover source", type=TrackType.AUDIO))
    clip = AudioClip(path=str(source), start_ticks=960, duration_ticks=1920, offset_ticks=480)
    audio_track.clips.append(clip)
    store.save(project)
    monkeypatch.setattr(
        "bdf_studio.importers.audio.transcribe_lyric_words",
        lambda _path: ([{"text": "word", "start": 0.2, "end": 0.6}], "en"),
    )

    class MovingRecordingVocalEngine(RecordingVocalEngine):
        def convert_voice(self, source_audio: Path, reference_voice: Path, output_path: Path, cancellation=None, progress=None, pitch_shift=0, auto_shift=False) -> Path:
            current = store.get(project.id)
            current.tracks[-1].clips[0].start_ticks = 1440
            store.save(current)
            return super().convert_voice(source_audio, reference_voice, output_path, cancellation=cancellation, progress=progress, pitch_shift=pitch_shift, auto_shift=auto_shift)

    service = RenderService(store, tmp_path / "renders")
    recorder = MovingRecordingVocalEngine()
    service.vocal_engine = recorder
    job = service.create_job(project.id, RenderMode.SVC, source_audio=str(source), reference_voice=str(reference), clip_id=clip.id)
    assert job.source_start_s == pytest.approx(0.5)
    assert job.source_end_s == pytest.approx(2.5)
    assert job.arrangement_start_ticks == 960

    result = asyncio.run(service.run_svc(job.id, str(source), str(reference)))
    assert result.status == RenderJobStatus.COMPLETED
    excerpt_path = recorder.convert_calls[0]["source"]
    assert excerpt_path.name == "source_segment_excerpt.wav"
    excerpt, excerpt_sr = sf.read(str(excerpt_path))
    original, original_sr = sf.read(str(source))
    assert excerpt_sr == original_sr == sr
    assert len(excerpt) == sr * 2
    assert excerpt[0] == pytest.approx(original[sr // 2], abs=2e-5)

    updated = store.get(project.id)
    conversion = updated.tracks[-1]
    assert conversion.clips[0].start_ticks == 1440
    assert conversion.clips[0].duration_ticks == 1920
    provenance = updated.metadata["svc_conversions"][-1]
    assert provenance["clip_id"] == clip.id
    assert provenance["source_start_s"] == pytest.approx(0.5)
    assert provenance["source_end_s"] == pytest.approx(2.5)
    assert provenance["pitch_shift"] == 0
    assert provenance["auto_shift"] is False
    assert recorder.convert_calls[0]["pitch_shift"] == 0
    assert recorder.convert_calls[0]["auto_shift"] is False


def test_svc_rejects_ambiguous_duplicate_source_clips_without_clip_id(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("ambiguous-svc")
    source = tmp_path / "source.wav"
    sf.write(str(source), np.zeros(24000, dtype=np.float32), 24000)
    track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    track.clips.extend([
        AudioClip(path=str(source), start_ticks=0, duration_ticks=960),
        AudioClip(path=str(source), start_ticks=960, duration_ticks=960),
    ])
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    with pytest.raises(ValueError, match="clip_id"):
        service.create_job(project.id, RenderMode.SVC, source_audio=str(source), reference_voice=str(tmp_path / "ref.wav"))


def test_stem_separation_extracts_clip_segment_and_aligns_stems_to_current_position(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    t = np.arange(sr * 3) / sr
    source = tmp_path / "mixture.wav"
    sf.write(str(source), 0.2 * np.sin(2 * np.pi * 220 * t) + 0.1 * np.sin(2 * np.pi * 880 * t), sr)
    store = ProjectStore(tmp_path / "projects")
    project = store.create("clip-aware-separation")
    project.bpm = 120
    audio_track = project.add_track(Track(name="Mixture", type=TrackType.AUDIO))
    clip = AudioClip(path=str(source), start_ticks=960, duration_ticks=1920, offset_ticks=480)
    audio_track.clips.append(clip)
    store.save(project)

    from bdf_studio.engines.fixture import fixture_separate_stems as real_fixture
    seen = {}

    def moving_fixture(source_audio: Path, vocal_output: Path, accompaniment_output: Path, progress=None):
        seen["source"] = Path(source_audio)
        current = store.get(project.id)
        current.tracks[-1].clips[0].start_ticks = 1440
        store.save(current)
        return real_fixture(source_audio, vocal_output, accompaniment_output, progress=progress)

    monkeypatch.setattr("bdf_studio.server.render_service.fixture_separate_stems", moving_fixture)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SEPARATE, source_audio=str(source), clip_id=clip.id)
    assert job.source_start_s == pytest.approx(0.5)
    assert job.source_end_s == pytest.approx(2.5)
    assert job.arrangement_start_ticks == 960
    result = asyncio.run(service.run_separation(job.id, str(source)))
    assert result.status == RenderJobStatus.COMPLETED
    excerpt, excerpt_sr = sf.read(str(seen["source"]))
    original, original_sr = sf.read(str(source))
    assert excerpt_sr == original_sr == sr
    assert len(excerpt) == sr * 2
    assert excerpt[0] == pytest.approx(original[sr // 2], abs=2e-5)

    updated = store.get(project.id)
    stem_tracks = updated.tracks[-2:]
    assert [track.clips[0].start_ticks for track in stem_tracks] == [1440, 1440]
    assert [track.clips[0].duration_ticks for track in stem_tracks] == [1920, 1920]
    provenance = updated.metadata["stem_separations"][-1]
    assert provenance["clip_id"] == clip.id
    assert provenance["source_start_s"] == pytest.approx(0.5)
    assert provenance["source_end_s"] == pytest.approx(2.5)


def test_svc_creates_editable_score_track_aligned_to_clip(monkeypatch, tmp_path):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    source = tmp_path / "svc-source.wav"
    reference = tmp_path / "svc-reference.wav"
    sf.write(str(source), np.linspace(-0.2, 0.2, sr * 2, dtype=np.float32), sr)
    sf.write(str(reference), np.zeros(sr, dtype=np.float32), sr)
    store = ProjectStore(tmp_path / "projects")
    project = store.create("editable-svc-score")
    audio_track = project.add_track(Track(name="Source", type=TrackType.AUDIO))
    clip = AudioClip(path=str(source), start_ticks=960, duration_ticks=1920)
    audio_track.clips.append(clip)
    store.save(project)
    monkeypatch.setattr("bdf_studio.importers.audio.transcribe_lyric_words", lambda _path: ([{"text": "hello", "start": 0.1, "end": 0.5}], "en"))
    monkeypatch.setattr(
        "bdf_studio.importers.audio.audio_to_midi_notes",
        lambda _path, _project: [Note(start_ticks=0, duration_ticks=480, pitch=60)],
    )
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVC, source_audio=str(source), reference_voice=str(reference), clip_id=clip.id)
    result = asyncio.run(service.run_svc(job.id, str(source), str(reference)))
    assert result.status == RenderJobStatus.COMPLETED
    updated = store.get(project.id)
    score_tracks = [track for track in updated.tracks if track.name.startswith("SVC score —")]
    assert len(score_tracks) == 1
    score = score_tracks[0]
    assert score.type == TrackType.VOCAL
    assert score.reference_voice_path == str(reference)
    assert score.notes[0].start_ticks == 960
    assert score.notes[0].lyric == "hello"
    provenance = updated.metadata["svc_conversions"][-1]
    assert provenance["editable_track_id"] == score.id
    assert provenance["editable_note_count"] == 1
    assert provenance["editable_score_error"] is None

def test_text2music_generates_instrumental_at_arrangement_position(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("text2music")
    project.bpm = 120
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(
        project.id,
        RenderMode.TEXT2MUSIC,
        caption="sparse cinematic electronica",
        duration_seconds=4.0,
        arrangement_start_ticks=960,
    )
    assert job.source_audio is None
    assert job.duration_seconds == pytest.approx(4.0)
    assert job.arrangement_start_ticks == 960
    assert service._can_recover(job)

    result = asyncio.run(service.run_music_generation(job.id, None, "sparse cinematic electronica"))
    assert result.status == "completed"
    output_audio, sr = read_audio(Path(result.output_path))
    assert len(output_audio) / sr == pytest.approx(4.0, abs=0.02)

    updated = store.get(project.id)
    generated_track = next(track for track in updated.tracks if track.type == TrackType.ACCOMPANIMENT)
    generated = generated_track.clips[-1]
    assert generated.label == "Generated instrumental"
    assert generated.start_ticks == 960
    assert generated.duration_ticks == 3840
    assert generated.created_by_job_id == job.id
    assert generated_track.created_by_job_id == job.id


def test_text2music_passes_optional_lyrics_and_labels_generated_song(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("text2music-lyrics")
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    captured = []
    original = service.music_engine.text_to_music

    def capturing_text_to_music(output_path, caption, duration, bpm, lyrics="[Instrumental]", **kwargs):
        captured.append(lyrics)
        return original(output_path, caption, duration, bpm, lyrics, **kwargs)

    service.music_engine.text_to_music = capturing_text_to_music
    job = service.create_job(
        project.id,
        RenderMode.TEXT2MUSIC,
        caption="bright synth pop",
        lyrics="La la la\nWe sing tonight",
        duration_seconds=2.0,
        arrangement_start_ticks=480,
    )
    assert job.lyrics == "La la la\nWe sing tonight"
    result = asyncio.run(service.run_music_generation(job.id, None, "bright synth pop"))
    assert result.status == "completed"
    assert captured == ["La la la\nWe sing tonight"]
    updated = store.get(project.id)
    generated = next(clip for track in updated.tracks for clip in track.clips if clip.created_by_job_id == job.id)
    assert generated.label == "Generated song"
    assert generated.start_ticks == 480

    with pytest.raises(ValueError, match="lyrics apply only"):
        service.create_job(project.id, RenderMode.SVC, source_audio="source.wav", reference_voice="reference.wav", lyrics="not valid")


def test_text2music_validation_and_recovery_contract(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("text2music-validation")
    store.save(project)
    service = RenderService(store, tmp_path / "renders")

    with pytest.raises(ValueError, match="non-empty style caption"):
        service.create_job(project.id, RenderMode.TEXT2MUSIC, caption=" ", duration_seconds=4, arrangement_start_ticks=0)
    with pytest.raises(ValueError, match="between 1 and 180"):
        service.create_job(project.id, RenderMode.TEXT2MUSIC, caption="test", duration_seconds=0.5, arrangement_start_ticks=0)

    job = service.create_job(project.id, RenderMode.TEXT2MUSIC, caption="test", duration_seconds=2, arrangement_start_ticks=480)
    assert service._can_recover(job)
    coro = service.recovery_coro(job)
    assert asyncio.iscoroutine(coro)
    coro.close()

def test_acestep_text2music_uses_instrumental_text2music_task_and_cancellation_contract():
    source = Path("bdf_studio/engines/acestep.py").read_text(encoding="utf-8")
    fn = source.split("def text_to_music", 1)[1]
    assert '"task_type": "text2music"' in fn
    assert '"instrumental": lyrics.strip().lower() == "[instrumental]"' in fn
    # text2music duration is clamped/sanitized before hitting the engine payload
    assert '"duration": round(generation_duration, 2)' in fn
    assert '"bpm": round(bpm)' in fn
    assert "cancellation,\n            progress," in fn



def test_vocal_render_excludes_notes_in_deactivated_clips(monkeypatch, tmp_path):
    from bdf_studio.core.models import VocalClip

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture-disabled-clips")
    track = project.add_track(Track(name="Lead"))
    first = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    second = track.add_note(Note(start_ticks=960, duration_ticks=480, pitch=64, lyric="好"))
    clip1 = VocalClip(start_ticks=0, duration_ticks=480, name="Active")
    clip2 = VocalClip(start_ticks=960, duration_ticks=480, name="Muted", disabled=True)
    first.clip_id = clip1.id
    second.clip_id = clip2.id
    track.vocal_clips = [clip1, clip2]
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    captured = []
    original_render = service.vocal_engine.render_score
    def capturing_render(project, rendered_track, output_path, **kwargs):
        captured.append([(note.start_ticks, note.pitch, note.lyric) for note in rendered_track.notes])
        return original_render(project, rendered_track, output_path, **kwargs)
    service.vocal_engine.render_score = capturing_render

    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == RenderJobStatus.COMPLETED
    assert captured == [[(0, 60, "你")]]

    clip1.disabled = True
    store.save(project)
    empty_job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    empty_result = asyncio.run(service.run_vocal_render(empty_job.id))
    assert empty_result.status == RenderJobStatus.FAILED
    assert "active vocal clip" in empty_result.message


def test_vocal_clip_local_automation_migration_and_render_input(monkeypatch, tmp_path):
    from bdf_studio.core.models import EnvelopePoint, VocalClip

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture-clip-automation")
    track = project.add_track(Track(name="Lead"))
    first = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    second = track.add_note(Note(start_ticks=960, duration_ticks=480, pitch=64, lyric="好"))
    active = VocalClip(start_ticks=0, duration_ticks=480, name="Active")
    muted = VocalClip(start_ticks=960, duration_ticks=480, name="Muted", disabled=True)
    first.clip_id = active.id
    second.clip_id = muted.id
    track.vocal_clips = [active, muted]
    track.automation.pitch_cents = [
        EnvelopePoint(ticks=120, value=100),
        EnvelopePoint(ticks=2000, value=300),
    ]
    muted.automation.pitch_cents = [EnvelopePoint(ticks=960, value=-200)]
    store.save(project)

    assert [point.ticks for point in track.automation.pitch_cents] == [2000]
    assert [(point.ticks, point.value) for point in active.automation.pitch_cents] == [(120, 100)]
    effective = track.active_vocal_automation().pitch_cents
    assert [(point.ticks, point.value) for point in effective] == [(120, 100), (2000, 300)]

    service = RenderService(store, tmp_path / "renders")
    captured = []
    original_render = service.vocal_engine.render_score
    def capturing_render(project, rendered_track, output_path, **kwargs):
        captured.append([(point.ticks, point.value) for point in rendered_track.automation.pitch_cents])
        return original_render(project, rendered_track, output_path, **kwargs)
    service.vocal_engine.render_score = capturing_render

    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == RenderJobStatus.COMPLETED
    assert len(captured) == 1
    assert captured[0][:2] == [(0, 100.0), (120, 100.0)]
    assert captured[0][2][0] == 480
    assert captured[0][2][1] == pytest.approx(100.0 + (300.0 - 100.0) * 360.0 / 1880.0)

def test_cross_clip_melisma_seed_renders_clip_locally_and_invalidates_dependent_cache(monkeypatch, tmp_path):
    from bdf_studio.core.models import VocalClip

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture-cross-clip-melisma")
    track = project.tracks[0]
    first_clip = VocalClip(start_ticks=0, duration_ticks=480, name="source")
    second_clip = VocalClip(start_ticks=480, duration_ticks=480, name="continuation")
    third_clip = VocalClip(start_ticks=1920, duration_ticks=480, name="independent")
    track.vocal_clips = [first_clip, second_clip, third_clip]
    source = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    continuation = track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="-"))
    independent = track.add_note(Note(start_ticks=1920, duration_ticks=480, pitch=64, lyric="呀"))
    source.clip_id = first_clip.id
    continuation.clip_id = second_clip.id
    independent.clip_id = third_clip.id
    from bdf_studio.core.editing import validate_project
    validate_project(project)
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    captured = []
    original_render = service.vocal_engine.render_score
    def capturing_render(project, rendered_track, output_path, **kwargs):
        captured.append(kwargs.get("continuation_seed"))
        return original_render(project, rendered_track, output_path, **kwargs)
    service.vocal_engine.render_score = capturing_render

    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == RenderJobStatus.COMPLETED
    assert "clip-local 3 clip(s), 0 cache reuse(s)" in result.message
    assert captured[0] is None
    assert captured[1]["lyric"] == "你"
    assert captured[1]["language"] == "zh"
    assert captured[1]["phoneme_symbols"]
    assert captured[2] is None

    state = store.get(project.id)
    clips = state.tracks[0].vocal_clips
    first_paths = [clip.render_path for clip in clips]
    assert all(first_paths)

    state.tracks[0].notes[0].lyric = "好"
    state.tracks[0].notes[0].phonemes = []
    validate_project(state)
    store.save(state)
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == RenderJobStatus.COMPLETED
    assert "clip-local 3 clip(s), 1 cache reuse(s)" in result.message
    state = store.get(project.id)
    clips = state.tracks[0].vocal_clips
    assert clips[0].render_path != first_paths[0]
    assert clips[1].render_path != first_paths[1]
    assert clips[2].render_path == first_paths[2]



def test_outside_shell_breath_renders_clip_locally_and_reuses_neural_clip_cache(monkeypatch, tmp_path):
    from bdf_studio.core.editing import validate_project
    from bdf_studio.core.models import VocalClip

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    reference = np.zeros(sr * 2, dtype=np.float32)
    rng = np.random.default_rng(31)
    reference[int(0.15 * sr):int(0.75 * sr)] = rng.normal(0.0, 0.08, int(0.60 * sr)).astype(np.float32)
    reference_path = tmp_path / "breath-reference.wav"
    sf.write(reference_path, reference, sr)

    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture-gap-breath")
    track = project.tracks[0]
    first_clip = VocalClip(start_ticks=0, duration_ticks=480, name="first")
    second_clip = VocalClip(start_ticks=960, duration_ticks=480, name="second")
    track.vocal_clips = [first_clip, second_clip]
    first = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    second = track.add_note(Note(start_ticks=960, duration_ticks=480, pitch=64, lyric="呀"))
    first.clip_id = first_clip.id
    second.clip_id = second_clip.id
    breath = Breath(start_ticks=480, duration_ticks=240, intensity=1.0)
    track.breaths = [breath]
    track.reference_voice_path = str(reference_path)
    validate_project(project)
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    first_result = asyncio.run(service.run_vocal_render(job.id))
    assert first_result.status == RenderJobStatus.COMPLETED
    assert "clip-local 2 clip(s), 0 cache reuse(s)" in first_result.message
    assert "1 real-donor breath overlay(s)" in first_result.message
    first_audio, out_sr = read_audio(Path(first_result.output_path))
    breath_region = slice(int(0.56 * out_sr), int(0.70 * out_sr))
    first_breath_rms = float(np.sqrt(np.mean(first_audio[breath_region, 0] ** 2)))
    assert first_breath_rms > 0.004

    state = store.get(project.id)
    first_paths = [clip.render_path for clip in state.tracks[0].vocal_clips]
    assert all(first_paths)
    state.tracks[0].breaths[0].intensity = 1.8
    store.save(state)

    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    second_result = asyncio.run(service.run_vocal_render(job.id))
    assert second_result.status == RenderJobStatus.COMPLETED
    assert "clip-local 2 clip(s), 2 cache reuse(s)" in second_result.message
    state = store.get(project.id)
    assert [clip.render_path for clip in state.tracks[0].vocal_clips] == first_paths
    second_audio, second_sr = read_audio(Path(second_result.output_path))
    assert second_sr == out_sr
    second_breath_rms = float(np.sqrt(np.mean(second_audio[breath_region, 0] ** 2)))
    assert second_breath_rms > first_breath_rms * 1.25


def test_trailing_outside_shell_breath_extends_assembled_output(monkeypatch, tmp_path):
    from bdf_studio.core.models import VocalClip

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    reference = np.zeros(sr * 2, dtype=np.float32)
    rng = np.random.default_rng(32)
    reference[int(0.15 * sr):int(0.75 * sr)] = rng.normal(0.0, 0.08, int(0.60 * sr)).astype(np.float32)
    reference_path = tmp_path / "trailing-breath-reference.wav"
    sf.write(reference_path, reference, sr)

    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture-trailing-gap-breath")
    track = project.tracks[0]
    first_clip = VocalClip(start_ticks=0, duration_ticks=480, name="first")
    second_clip = VocalClip(start_ticks=960, duration_ticks=480, name="second")
    track.vocal_clips = [first_clip, second_clip]
    first = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    second = track.add_note(Note(start_ticks=960, duration_ticks=480, pitch=64, lyric="呀"))
    first.clip_id = first_clip.id
    second.clip_id = second_clip.id
    track.breaths = [Breath(start_ticks=480, duration_ticks=240, intensity=1.0)]
    track.reference_voice_path = str(reference_path)
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    first_job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    first_result = asyncio.run(service.run_vocal_render(first_job.id))
    assert first_result.status == RenderJobStatus.COMPLETED
    assert "clip-local 2 clip(s)" in first_result.message

    state = store.get(project.id)
    state.tracks[0].vocal_clips[1].disabled = True
    store.save(state)
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == RenderJobStatus.COMPLETED
    assert "clip-local 1 clip(s), 1 cache reuse(s)" in result.message
    assert "1 real-donor breath overlay(s)" in result.message
    assert "donor unavailable" not in result.message
    audio, out_sr = read_audio(Path(result.output_path))
    assert len(audio) / out_sr >= 0.745
    overlay = audio[int(0.54 * out_sr):int(0.70 * out_sr), 0]
    assert float(np.sqrt(np.mean(overlay ** 2))) > 0.004


def test_inactive_disabled_clip_breath_does_not_falsely_report_donor_failure(monkeypatch, tmp_path):
    from bdf_studio.core.models import VocalClip

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    reference = np.zeros(sr * 2, dtype=np.float32)
    rng = np.random.default_rng(33)
    reference[int(0.15 * sr):int(0.75 * sr)] = rng.normal(0.0, 0.08, int(0.60 * sr)).astype(np.float32)
    reference_path = tmp_path / "inactive-breath-reference.wav"
    sf.write(reference_path, reference, sr)

    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture-inactive-breath-message")
    track = project.tracks[0]
    active_clip = VocalClip(start_ticks=0, duration_ticks=480, name="active")
    disabled_clip = VocalClip(start_ticks=960, duration_ticks=480, name="disabled", disabled=True)
    track.vocal_clips = [active_clip, disabled_clip]
    active = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    inactive = track.add_note(Note(start_ticks=960, duration_ticks=480, pitch=64, lyric="呀"))
    active.clip_id = active_clip.id
    inactive.clip_id = disabled_clip.id
    track.breaths = [Breath(start_ticks=1000, duration_ticks=240, intensity=1.0)]
    track.reference_voice_path = str(reference_path)
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == RenderJobStatus.COMPLETED
    assert "donor unavailable" not in result.message
    assert "out-of-range/too-short" not in result.message
    assert result.message.startswith("completed")
    assert store.get(project.id).tracks[0].vocal_render_mode == "clip_local"


def test_donor_available_too_short_breath_reports_skip_not_donor_failure(monkeypatch, tmp_path):
    from bdf_studio.core.models import VocalClip

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    sr = 24000
    reference = np.zeros(sr * 2, dtype=np.float32)
    rng = np.random.default_rng(34)
    reference[int(0.15 * sr):int(0.75 * sr)] = rng.normal(0.0, 0.08, int(0.60 * sr)).astype(np.float32)
    reference_path = tmp_path / "short-breath-reference.wav"
    sf.write(reference_path, reference, sr)

    store = ProjectStore(tmp_path / "projects")
    project = store.create("fixture-short-breath-message")
    track = project.tracks[0]
    clip = VocalClip(start_ticks=0, duration_ticks=480, name="active")
    track.vocal_clips = [clip]
    note = track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    note.clip_id = clip.id
    track.breaths = [Breath(start_ticks=480, duration_ticks=1, intensity=1.0)]
    track.reference_voice_path = str(reference_path)
    store.save(project)

    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == RenderJobStatus.COMPLETED
    assert "breath events out-of-range/too-short" in result.message
    assert "donor unavailable" not in result.message
    diagnostic_text = Path(result.diagnostic_path).read_bytes()
    assert diagnostic_text

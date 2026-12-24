"""Stage A2 regression tests for engines, libraries, render service, CLI, and MCP."""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core import diffsinger_library, fx_library, instrument_library, media_library, open_catalog, sound_pool, voice_library
from bdf_studio.core.freeze import FrozenTrackLockError, freeze_context_hash, freeze_source_hash
from bdf_studio.core.models import (
    AudioClip,
    EnvelopePoint,
    FrozenTrackState,
    MidiClip,
    MidiControlPoint,
    MidiNote,
    Note,
    Project,
    RenderJob,
    RenderJobStatus,
    RenderMode,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines import _acestep_runner, acestep, downloader, fixture, fluidsynth, plugins, separation, soulx, vram
from bdf_studio.engines.processes import CancellationToken, JobCancelled
from bdf_studio.server.events import event_bus
from bdf_studio.server.render_service import MAX_PERSISTED_TERMINAL_JOBS, RenderService


def _write_wav(path: Path, seconds: float = 0.5, sr: int = 44100) -> Path:
    t = np.arange(int(seconds * sr), dtype=np.float32) / float(sr)
    sf.write(str(path), (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)
    return path


def test_vram_env_fallback_and_demucs_model_validation(monkeypatch):
    for bad in ("", "abc", "-1", "nan", "inf"):
        monkeypatch.setenv("BDF_STUDIO_VRAM_BUDGET_GB", bad)
        mgr = vram.VRAMManager()
        assert mgr.budget_gb == 12.0

    with pytest.raises(ValueError, match="unsupported Demucs model"):
        separation.DemucsStemSeparator(model="invalid_evil_model")
    assert separation.DemucsStemSeparator(model="htdemucs").model == "htdemucs"


def test_soulx_phoneset_fallback_sanitized_error_and_hf_compat(tmp_path: Path):
    phoneset = soulx._load_phoneset(tmp_path / "missing_repo")
    assert len(phoneset) >= 2000

    summary = soulx._summarize_subprocess_failure(
        'Traceback (most recent call last):\n  File "C:\\Users\\Alice\\a.py", line 1\nImportError: boom at C:\\Users\\Alice\\secret.pt\n',
        "SoulX",
        1,
    )
    assert "Traceback" not in summary
    assert "Alice" not in summary
    assert "ImportError: boom" in summary

    downloader.ensure_huggingface_hub_compat()


def test_acestep_bounds_turing_bf16_downgrade_and_fluidsynth_guards(tmp_path: Path, monkeypatch):
    eng = acestep.ACEStepEngine(repo_path=tmp_path)
    with pytest.raises(ValueError, match="600"):
        eng.text_to_music(tmp_path / "out.wav", "cap", 601.0, 120.0)

    fake_torch = types.SimpleNamespace(
        cuda=types.SimpleNamespace(is_available=lambda: True, get_device_capability=lambda _idx: (7, 5))
    )
    monkeypatch.setenv("ACESTEP_DTYPE", "bfloat16")
    with patch.dict(sys.modules, {"torch": fake_torch}):
        assert _acestep_runner.resolve_runner_cuda_dtype("cuda") == "float32"

    # FluidSynth clamping, noteon-before-noteoff, invalid cc key handling
    p = Project(title="FS", bpm=120, ppq=480)
    t = p.add_track(Track(name="M", type=TrackType.MIDI))
    mc = MidiClip(
        name="MC",
        start_ticks=0,
        duration_ticks=480,
        notes=[MidiNote(start_ticks=0, duration_ticks=1, pitch=60, velocity=100)],
    )
    # Bypass Pydantic to simulate out-of-range runtime note values and corrupt controller key
    mc.__dict__["controller_curves"] = {"cc_bad": [MidiControlPoint(tick=0, value=50)]}
    mc.notes[0].__dict__["pitch"] = 150
    mc.notes[0].__dict__["velocity"] = 200
    captured_events = []

    class FakeSynth:
        def __init__(self, *_a, **_kw):
            pass

        def render(self, events, total_samples, *, cancellation=None):
            captured_events.extend(events)
            return np.zeros((total_samples, 2), dtype=np.float32)

        def close(self):
            pass

    with (
        patch.object(fluidsynth, "fluidsynth_status", return_value={"available": True, "soundfont_path": "fake.sf2"}),
        patch.object(fluidsynth, "_Synth", FakeSynth),
    ):
        fluidsynth.render_midi_clip(p, t, mc, 48000, tail_seconds=0.05)

    note_events = [ev for ev in captured_events if ev[1] in (3, 4)]
    assert note_events[0][1] == 4  # noteon first
    assert note_events[1][1] == 3  # noteoff after
    assert note_events[0][2][1] == 127 and note_events[0][2][2] == 127


def test_plugins_step_zero_stereo_output_multitap_and_bundle_cap(tmp_path: Path):
    param = SimpleNamespace(
        python_name="mix",
        name="Mix",
        min_value=0.0,
        max_value=1.0,
        step_size=0.0,
        approximate_step_size=0.123,
        type=float,
        is_boolean=False,
        is_discrete=False,
        valid_values=[],
    )
    plugin_stub = SimpleNamespace(parameters={"mix": param}, mix=0.5)
    meta, _ = plugins._parameter_metadata(plugin_stub)
    assert meta[0]["step_size"] == 0.0

    # Mono input with stereo plugin preserves stereo output & multi-tap delay continues across 1 silent chunk
    call_idx = {"n": 0}

    class MultiTapStereoPlugin:
        is_effect = True

        def process(self, buf, sr, reset=False):
            call_idx["n"] += 1
            n = buf.shape[1]
            if call_idx["n"] == 1:
                return np.vstack([np.full(n, 0.5, dtype=np.float32), np.full(n, -0.5, dtype=np.float32)])
            if call_idx["n"] == 2:
                return np.vstack([np.full(n, 0.2, dtype=np.float32), np.full(n, 0.2, dtype=np.float32)])
            if call_idx["n"] == 3:
                return np.zeros((2, n), dtype=np.float32)  # 1 silent gap between taps
            if call_idx["n"] == 4:
                return np.vstack([np.full(n, 0.15, dtype=np.float32), np.full(n, 0.15, dtype=np.float32)])
            return np.zeros((2, n), dtype=np.float32)

    fake_bundle = tmp_path / "delay.vst3"
    fake_bundle.write_bytes(b"vst3")
    from bdf_studio.core.models import EffectInstance, ExternalPluginSettings

    fx = EffectInstance(
        type="external_plugin",
        external_plugin=ExternalPluginSettings(path=str(fake_bundle), format="vst3", name="Delay", kind="effect"),
    )
    fake_host = SimpleNamespace(load_plugin=lambda *_a, **_kw: MultiTapStereoPlugin())
    with patch.object(plugins, "_require_host_module", return_value=fake_host):
        out = plugins._process_external_plugin_in_process(fx, np.ones((100, 1), dtype=np.float32), 100, preserve_tail=True)
    assert out.shape[1] == 2
    assert call_idx["n"] >= 4


def test_fixture_cancellation_and_speech_sample_rate(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    src = _write_wav(tmp_path / "src.wav")
    ref = _write_wav(tmp_path / "ref.wav")
    tok = CancellationToken()
    tok.cancel()
    ve = fixture.FixtureVocalEngine()
    me = fixture.FixtureMusicEngine()
    with pytest.raises(JobCancelled):
        ve.convert_voice(src, ref, tmp_path / "o1.wav", cancellation=tok)
    with pytest.raises(JobCancelled):
        me.vocal_to_bgm(src, tmp_path / "o2.wav", "cap", 2.0, 120.0, cancellation=tok)
    with pytest.raises(JobCancelled):
        me.instrument_layer(src, tmp_path / "o3.wav", "bass", "cap", 2.0, 120.0, cancellation=tok)
    with pytest.raises(JobCancelled):
        me.extract_stem(src, tmp_path / "o4.wav", "drums", cancellation=tok)
    with pytest.raises(JobCancelled):
        me.cover_generate(src, tmp_path / "o5.wav", "cap", 0.8, cancellation=tok)
    with pytest.raises(JobCancelled):
        me.repaint(src, tmp_path / "o6.wav", 0.0, 0.2, "cap", cancellation=tok)

    se = fixture.FixtureSpeechEngine()
    speech_out = se.synthesize(tmp_path / "speech.wav", "Hello world", "en_US-lessac-medium")
    assert sf.info(str(speech_out)).samplerate == 44100


def test_diffsinger_cp932_zip_and_corrupt_library_json_errors(tmp_path: Path):
    # Craft genuine legacy CP932 (non-UTF-8 flag) ZIP archive
    raw_zip = tmp_path / "clean_cp932.zip"
    cp932_name = "初音ミク/character.txt".encode("cp932")
    class _Cp932ZipInfo(zipfile.ZipInfo):
        def _encodeFilenameFlags(self):
            return cp932_name, self.flag_bits & ~0x800

    with zipfile.ZipFile(raw_zip, "w") as zf:
        zi = _Cp932ZipInfo("placeholder")
        zf.writestr(zi, "name=Miku\n")
    dest = tmp_path / "extracted"
    diffsinger_library._safe_extract_zip(raw_zip, dest)
    assert (dest / "初音ミク" / "character.txt").is_file()

    # Corrupt JSON loaders fail closed
    sp_root = tmp_path / "sp"
    sp_root.mkdir()
    (sp_root / "index.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        sound_pool.load_pool_index(sp_root)

    vl = voice_library.VoiceLibrary(tmp_path / "voices")
    vl.library_state_path.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        vl.load_library_state()

    m_root = tmp_path / "media"
    m_root.mkdir()
    (m_root / "media_metadata.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        media_library.load_media_metadata(m_root)
    (m_root / "media_smart_collections.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        media_library.load_smart_collections(m_root)

    fx_root = tmp_path / "fx"
    fx_root.mkdir()
    fx_library.state_path(fx_root).write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        fx_library.load_state(fx_root)

    il = instrument_library.InstrumentLibrary(tmp_path / "inst")
    il.presets_path.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        il.list_presets()


def test_render_service_pruning_svc_ref_validation_and_repaint_drift(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    render_root = tmp_path / "renders"
    render_root.mkdir()
    proj = store.create("RS")
    wav = _write_wav(tmp_path / "clip.wav")

    # 300 completed jobs get pruned on reload
    bulk = [
        RenderJob(
            id=f"job_{i:04d}",
            project_id=proj.id,
            mode=RenderMode.TEXT2MUSIC,
            status=RenderJobStatus.COMPLETED,
            created_at=float(i),
            finished_at=float(i),
        ).model_dump(mode="json")
        for i in range(300)
    ]
    (render_root / "jobs.json").write_text(json.dumps(bulk), encoding="utf-8")
    svc = RenderService(store, render_root)
    assert len(svc.jobs) == MAX_PERSISTED_TERMINAL_JOBS

    # SVC requires reference_voice upfront
    with pytest.raises(ValueError, match="reference_voice"):
        svc.create_job(proj.id, RenderMode.SVC, source_audio=str(wav))

    # Frozen vocal track rejected upfront in create_job
    vt = proj.tracks[0]
    fclip = AudioClip(path=str(wav), start_ticks=0, duration_ticks=480)
    vt.clips = [fclip]
    vt.frozen = FrozenTrackState(
        audio_path=str(wav),
        audio_clip_id=fclip.id,
        duration_ticks=480,
        source_hash=freeze_source_hash(vt),
        context_hash=freeze_context_hash(proj),
    )
    store.save(proj)
    with pytest.raises(FrozenTrackLockError):
        svc.create_job(proj.id, RenderMode.SVS_SCORE, track_id=vt.id)

    # REPAINT drift detection rejects modified clip during render
    proj2 = store.create("RepaintDrift")
    at = proj2.add_track(Track(name="BGM", type=TrackType.AUDIO))
    clip = AudioClip(path=str(wav), start_ticks=0, duration_ticks=960)
    at.clips = [clip]
    store.save(proj2)
    job = svc.create_job(proj2.id, RenderMode.REPAINT, source_audio=str(wav), clip_id=clip.id, start_s=0.0, end_s=0.3, caption="rock")

    real_repaint = svc.music_engine.repaint

    def _mutate_during_repaint(*args, **kwargs):
        latest = store.get(proj2.id)
        latest.tracks[-1].clips[0].offset_ticks = 120
        store.save(latest)
        return real_repaint(*args, **kwargs)

    with patch.object(svc.music_engine, "repaint", side_effect=_mutate_during_repaint):
        res = asyncio.run(svc.run_music_generation(job.id, str(wav), "rock", 0.0, 0.3))
    assert res.status == RenderJobStatus.FAILED
    assert "modified during rendering" in (res.error or "")
    assert job.id not in svc._cancel_tokens


def test_cli_and_mcp_security_frozen_and_transpose_parity(tmp_path: Path, monkeypatch):
    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp

    data_dir = tmp_path / "data"
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(data_dir / "projects")
    service = RenderService(store, data_dir / "renders")
    monkeypatch.setattr(mcp, "DATA", data_dir)
    monkeypatch.setattr(mcp, "UPLOADS", data_dir / "uploads")
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "render_service", service)
    monkeypatch.setattr(cli, "DATA", data_dir)
    monkeypatch.setattr(cli, "services", lambda: (store, service))
    proj = store.create("Parity")
    vt = proj.tracks[0]
    vt.notes = [Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你")]
    vc = VocalClip(name="VC", start_ticks=0, duration_ticks=480)
    vc.automation.pitch_cents = [EnvelopePoint(ticks=0, value=0.0, absolute_pitch=60.0)]
    vt.vocal_clips = [vc]
    store.save(proj)

    # TBUS-14: transpose shifts absolute_pitch
    mcp.transpose_track(proj.id, vt.id, 5)
    after = store.get(proj.id)
    assert after.tracks[0].notes[0].pitch == 65
    assert after.tracks[0].vocal_clips[0].automation.pitch_cents[0].absolute_pitch == 65.0

    # TPL-05: outside-workspace media blocked on CLI & MCP save_template
    outside = _write_wav(tmp_path / "outside_secret.wav")
    after.tracks[0].reference_voice_path = str(outside)
    store.save(after)
    with pytest.raises(ValueError, match="outside managed workspace"):
        mcp.save_project_template(proj.id, "ExfilMCP")
    with pytest.raises(ValueError, match="outside managed workspace"):
        cli.cmd_save_template(SimpleNamespace(project=proj.id, name="ExfilCLI", description="", tags=""))

    # EXPD-06 & EXPD-07: flash invalid mode & speech/flash output_path validation
    with pytest.raises(ValueError, match="flash mode"):
        asyncio.run(mcp.flash_generate_from_score(proj.id, "cap", mode="scroe_typo"))
    with pytest.raises(ValueError, match="output_path"):
        asyncio.run(mcp.flash_generate_from_score(proj.id, "cap", mode="score", output_path=str(tmp_path / "bad.txt")))
    monkeypatch.setenv("BDF_STUDIO_MCP_EXPORT_ROOT", str(data_dir / "exports"))
    with pytest.raises(ValueError, match="BDF_STUDIO_MCP_EXPORT_ROOT"):
        asyncio.run(mcp.preview_speech_line(proj.id, "hi", str(tmp_path / "escape.wav")))

    # VCOMP-06: non-dict video_composer_sessions raises ValueError instead of AttributeError
    after.metadata["video_composer_sessions"] = ["not-a-dict"]
    store.save(after)
    with pytest.raises(ValueError, match="objects"):
        asyncio.run(mcp.video_compose_music(proj.id, "score", session_id="s1"))

    # PLGFX-05 & VRND-00: frozen track rejected before plugin inspection or render
    after.tracks[0].reference_voice_path = None
    fclip2 = AudioClip(path=str(outside), start_ticks=0, duration_ticks=480)
    after.tracks[0].clips = [fclip2]
    after.tracks[0].frozen = FrozenTrackState(
        audio_path=str(outside),
        audio_clip_id=fclip2.id,
        duration_ticks=480,
        source_hash=freeze_source_hash(after.tracks[0]),
        context_hash=freeze_context_hash(after),
    )
    store.save(after)
    with pytest.raises(FrozenTrackLockError):
        mcp.add_external_plugin_effect(proj.id, str(tmp_path / "missing.vst3"), owner="track", owner_id=vt.id)
    with pytest.raises(FrozenTrackLockError):
        asyncio.run(mcp.render_vocal(proj.id, vt.id))

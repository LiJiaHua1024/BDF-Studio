from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bdf_studio import mcp_server
from bdf_studio.core import editing as editing_core
from bdf_studio.core import phonemes as phoneme_core
from bdf_studio.core.models import (
    EnvelopePoint,
    MidiClip,
    MidiControlPoint,
    MidiNote,
    Note,
    Project,
    Track,
    TrackType,
    VocalAutomation,
    VocalClip,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines import acestep as acestep_engine
from bdf_studio.engines import diffsinger as diffsinger_engine
from bdf_studio.engines import soulx as soulx_engine
from bdf_studio.engines import soulx_worker as soulx_worker_engine
from bdf_studio.server.render_service import (
    _ASYNC_LOCK_OWNER,
    RenderService,
    async_project_mutation_lock,
)


def test_soulx_worker_bf16_fallback_does_not_raise_unbound_local(tmp_path: Path, monkeypatch):
    save_dir = tmp_path / "soulx_out"
    calls: list[bool] = []

    class _FakeMod:
        @staticmethod
        def process(args, _cfg, _model):
            calls.append(bool(args.use_fp16))
            if args.use_fp16:
                raise RuntimeError("simulated bf16 instability")
            wav = np.sin(2.0 * np.pi * 220.0 * np.arange(0, 2400, dtype=np.float32) / 24000.0) * 0.2
            sf.write(str(Path(args.save_dir) / "generated.wav"), wav, 24000)

    def _fake_ensure(payload, op, cache, *, force_fp32: bool = False):
        if force_fp32:
            return _FakeMod, {}, object(), False, "fp32", False, 1.0
        return _FakeMod, {}, object(), False, "bf16", True, 1.0

    monkeypatch.setattr(soulx_worker_engine, "_ensure_real_model", _fake_ensure)
    result = soulx_worker_engine._run_real_op(
        {
            "op": "render_score",
            "model_path": str(tmp_path / "model.pt"),
            "config_path": str(tmp_path / "cfg.yaml"),
            "prompt_wav_path": str(tmp_path / "prompt.wav"),
            "prompt_metadata_path": str(tmp_path / "prompt.json"),
            "target_metadata_path": str(tmp_path / "target.json"),
            "save_dir": str(save_dir),
            "device": "cpu",
        },
        cache={},
    )
    assert calls == [True, False]
    assert result["ok"] is True
    assert result["precision"] == "fp32"
    assert result["precision_fallback"] == "fp32"


def test_acestep_m4a_source_duration_and_repaint_composite_fallback(tmp_path: Path, monkeypatch):
    m4a_src = tmp_path / "source.m4a"
    m4a_src.write_bytes(b"fake-m4a")
    out_wav = tmp_path / "repainted.wav"
    sr = 44100
    n_frames = sr // 2
    t = np.arange(n_frames, dtype=np.float64) / sr
    src_audio = np.column_stack([0.2 * np.sin(2.0 * np.pi * 220.0 * t), 0.2 * np.sin(2.0 * np.pi * 220.0 * t)])
    gen_audio = np.column_stack([0.25 * np.sin(2.0 * np.pi * 440.0 * t), 0.25 * np.sin(2.0 * np.pi * 440.0 * t)])
    sf.write(str(out_wav), gen_audio, sr)

    real_info = sf.info
    real_read = sf.read

    def _fail_m4a_info(path, *args, **kwargs):
        if str(path).endswith(".m4a"):
            raise RuntimeError("libsndfile unsupported m4a")
        return real_info(path, *args, **kwargs)

    def _fail_m4a_read(path, *args, **kwargs):
        if str(path).endswith(".m4a"):
            raise RuntimeError("libsndfile unsupported m4a")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(acestep_engine.sf, "info", _fail_m4a_info)
    monkeypatch.setattr(acestep_engine.sf, "read", _fail_m4a_read)
    monkeypatch.setattr(acestep_engine, "read_audio", lambda path: (src_audio, sr))

    dur = acestep_engine._target_duration_seconds({"src_audio": str(m4a_src)})
    assert dur == pytest.approx(0.5, rel=1e-3)

    composited_path = acestep_engine.composite_repaint_output(out_wav, m4a_src, start_s=0.1, end_s=0.35)
    assert composited_path == out_wav
    composited, composited_sr = real_read(str(composited_path), always_2d=True)
    assert composited_sr == sr
    assert composited.shape[0] == n_frames
    assert np.allclose(composited[: int(0.05 * sr)], src_audio[: int(0.05 * sr)], atol=1e-4)


def test_diffsinger_silent_gpu_cpu_fallback_reloads_fp32_model(tmp_path: Path, monkeypatch):
    fp32_model = tmp_path / "acoustic.onnx"
    fp16_model = tmp_path / "acoustic.fp16.onnx"
    fp32_model.write_bytes(b"fp32-onnx")
    fp16_model.write_bytes(b"fp16-onnx")

    engine = diffsinger_engine.DiffSingerEngine()
    monkeypatch.setattr(engine, "_providers", lambda: ("CUDAExecutionProvider", "CPUExecutionProvider"))
    monkeypatch.setattr(engine, "_resolve_precision", lambda: "fp16")
    monkeypatch.setattr(engine, "_trt_enabled_for", lambda _prov: False)
    monkeypatch.setattr(engine, "_maybe_fp16_model_path", lambda _res, _prim, _prec: (fp16_model, "fp16"))

    loaded_calls: list[tuple[str, list[object]]] = []

    class _FakeSession:
        def get_providers(self):
            return ["CPUExecutionProvider"]

    def _fake_session_ctor(path_str, sess_options=None, providers=None):
        loaded_calls.append((Path(path_str).name, list(providers or [])))
        return _FakeSession()

    monkeypatch.setattr(diffsinger_engine.ort, "InferenceSession", _fake_session_ctor)
    session = engine._get_session(fp32_model)
    assert isinstance(session, _FakeSession)
    assert [name for name, _ in loaded_calls] == ["acoustic.fp16.onnx", "acoustic.onnx"]
    assert engine._last_precision_fallback == "fp32"
    assert engine._last_precision == "fp32"
    assert engine._active_providers == ("CPUExecutionProvider",)


def test_mcp_export_video_passes_file_type(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "data")
    project = store.create("MCP Video Export Test")
    captured: dict[str, object] = {}

    def _fake_export(proj, output_path: Path, *, range_mode: str, settings, start_ticks, end_ticks):
        captured["range_mode"] = range_mode
        captured["file_type"] = settings.file_type
        output_path.write_bytes(b"fake-mov")

    monkeypatch.setattr(mcp_server, "_store", lambda: store)
    monkeypatch.setattr(mcp_server, "export_project_video", _fake_export)

    out_file = tmp_path / "out.mov"
    res = mcp_server.export_video(project.id, str(out_file), range_mode="full", file_type="mov")
    assert captured["file_type"] == "mov"
    assert '"file_type": "mov"' in res


def test_phoneme_yo_and_japanese_nasal_vowel_awareness():
    assert phoneme_core.ZERO_INITIAL_SYLLABLES["yo"] == "o"
    assert soulx_engine._NASAL_MANDARIN_FALLBACKS["yo"] == "o"
    assert phoneme_core._is_vowel("ɴ") is True
    assert phoneme_core._is_vowel("ja/ɴ") is True
    tokens = phoneme_core.japanese_tokens("かん")
    assert any(tok.symbol == "ɴ" and tok.is_vowel for tok in tokens)


def test_ripple_delete_time_range_updates_midi_clips_vocal_clips_and_automation():
    project = Project(title="Ripple Clips Test", bpm=120, ppq=480)
    midi_clip = MidiClip(
        id="mc_1",
        name="Synth",
        start_ticks=0,
        duration_ticks=1920,
        notes=[
            MidiNote(id="mn_left", start_ticks=120, duration_ticks=120, pitch=60, velocity=90),
            MidiNote(id="mn_mid", start_ticks=600, duration_ticks=120, pitch=62, velocity=90),
            MidiNote(id="mn_right", start_ticks=1200, duration_ticks=120, pitch=64, velocity=90),
        ],
        controller_curves={"cc1": [MidiControlPoint(tick=240, value=40), MidiControlPoint(tick=1200, value=100)]},
    )
    midi_track = project.add_track(Track(name="Keys", type=TrackType.MIDI, midi_clips=[midi_clip]))

    v_clip = VocalClip(
        id="vc_1",
        name="Lead Clip",
        start_ticks=0,
        duration_ticks=1920,
        render_path="renders/old.wav",
        render_revision=2,
        render_fingerprint="fp",
        automation=VocalAutomation(
            dynamic=[EnvelopePoint(ticks=0, value=0.4), EnvelopePoint(ticks=1200, value=0.9)],
            pitch_cents=[EnvelopePoint(ticks=240, value=15.0), EnvelopePoint(ticks=1440, value=30.0)],
        ),
    )
    vocal_track = project.add_track(
        Track(
            name="Lead",
            type=TrackType.VOCAL,
            language="zh",
            vocal_clips=[v_clip],
            notes=[
                Note(id="vn_left", clip_id="vc_1", start_ticks=0, duration_ticks=240, pitch=60, lyric="你"),
                Note(id="vn_mid", clip_id="vc_1", start_ticks=480, duration_ticks=240, pitch=62, lyric="好"),
                Note(id="vn_right", clip_id="vc_1", start_ticks=1200, duration_ticks=240, pitch=64, lyric="啊"),
            ],
        )
    )

    summary = editing_core.ripple_delete_time_range(project, 480, 960)
    assert summary["removed"]["notes"] == 1
    assert summary["removed"]["clips"] == 2
    updated_midi_track = next(t for t in project.tracks if t.id == midi_track.id)
    assert len(updated_midi_track.midi_clips) == 2
    left_mc, right_mc = updated_midi_track.midi_clips
    assert (left_mc.start_ticks, left_mc.duration_ticks) == (0, 480)
    assert (right_mc.start_ticks, right_mc.duration_ticks) == (480, 960)
    assert [n.pitch for n in left_mc.notes] == [60]
    assert [(n.pitch, n.start_ticks) for n in right_mc.notes] == [(64, 240)]

    updated_vocal_track = next(t for t in project.tracks if t.id == vocal_track.id)
    assert len(updated_vocal_track.vocal_clips) == 2
    left_vc, right_vc = updated_vocal_track.vocal_clips
    assert left_vc.id == "vc_1"
    assert (left_vc.start_ticks, left_vc.duration_ticks) == (0, 480)
    assert right_vc.id != "vc_1"
    assert (right_vc.start_ticks, right_vc.duration_ticks) == (480, 960)
    assert right_vc.render_path is None
    assert right_vc.render_fingerprint is None
    notes_by_lyric = {n.lyric: n for n in updated_vocal_track.notes}
    assert set(notes_by_lyric) == {"你", "啊"}
    assert notes_by_lyric["你"].clip_id == left_vc.id
    assert notes_by_lyric["啊"].clip_id == right_vc.id
    assert notes_by_lyric["啊"].start_ticks == 720
    assert any(pt.ticks == 720 for pt in right_vc.automation.dynamic)
    assert any(pt.ticks == 480 for pt in right_vc.automation.pitch_cents)
    assert any(pt.ticks == 480 for pt in left_vc.automation.pitch_cents)


def test_async_http_and_render_service_commit_lock_reentrancy_and_serialization(tmp_path: Path):
    store = ProjectStore(tmp_path / "data")
    service = RenderService(store, tmp_path / "renders")
    project = store.create("Lock Reentrancy Test")

    async def _exercise():
        external_entered = threading.Event()
        external_done = threading.Event()
        timeline: list[str] = []

        async with async_project_mutation_lock(store, project.id):
            timeline.append("http_acquired")

            def _same_request_commit():
                def _mutate(proj: Project):
                    proj.tracks[0].name = "HTTP First"
                return service._commit_project_mutation(project.id, _mutate)

            # Reentrant async lock entry on the same project must reuse the async owner token
            # cleanly without hanging on self-contention.
            async with async_project_mutation_lock(store, project.id):
                committed, _ = await asyncio.to_thread(_same_request_commit)
                assert committed is not None
                assert committed.tracks[0].name == "HTTP First"
            timeline.append("http_reentrant_committed")

            # A background worker (with _ASYNC_LOCK_OWNER cleared as in _drain_job_queue)
            # must block until the async lock releases.
            def _worker_commit():
                _ASYNC_LOCK_OWNER.set(None)
                external_entered.set()

                def _mutate(proj: Project):
                    proj.bpm = 135.0
                timeline.append("worker_waiting")
                service._commit_project_mutation(project.id, _mutate)
                timeline.append("worker_committed")
                external_done.set()

            worker = threading.Thread(target=_worker_commit, daemon=True)
            worker.start()
            assert external_entered.wait(timeout=2.0)
            await asyncio.sleep(0.05)
            assert not external_done.is_set()
            timeline.append("http_releasing")

        assert external_done.wait(timeout=3.0)
        worker.join(timeout=2.0)
        return timeline

    order = asyncio.run(_exercise())
    assert order.index("http_reentrant_committed") < order.index("http_releasing")
    assert order.index("http_releasing") < order.index("worker_committed")
    reloaded = store.get(project.id)
    assert reloaded.tracks[0].name == "HTTP First"
    assert reloaded.bpm == 135.0

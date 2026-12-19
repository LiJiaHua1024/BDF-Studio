from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.models import (
    EnvelopePoint,
    Note,
    Phoneme,
    Project,
    RenderJobStatus,
    RenderMode,
    TempoPoint,
    TimeSignature,
    TimeSignaturePoint,
    Track,
    TrackType,
    Vibrato,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.render_fingerprint import vocal_render_input_hash
from bdf_studio.engines.diffsinger import DiffSingerEngine, validate_speaker_mix
from bdf_studio.exporters.svp import export_svp
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.importers.svp import import_svp
from bdf_studio.importers.ustx import import_ustx
from bdf_studio.server.render_service import RenderService
from tests.test_diffsinger_engine import _StubSession, _write_fake_diffsinger_voicebank


class _Stage3StubSession(_StubSession):
    """Extend Stage 2 stub so acoustic mel reflects mean spk_embed cleanly."""

    def run(self, _output_names, feeds):
        self.recorded_calls.append((self.kind, feeds))
        if self.kind == "acoustic":
            f_len = feeds["f0"].shape[1]
            spk_bias = float(np.mean(feeds["spk_embed"])) * 0.25 if "spk_embed" in feeds else 0.0
            var_bias = float(np.mean(feeds["breathiness"])) * 0.01 + float(np.mean(feeds["tension"])) * 0.05
            return [np.full((1, f_len, 128), 1.0 + spk_bias + var_bias, dtype=np.float32)]
        return super().run(_output_names, feeds)


def _install_stub_ort(monkeypatch, recorded_calls: list[tuple[str, dict]]) -> None:
    def fake_session_factory(path, sess_options=None, providers=None):
        name = Path(path).name
        kind = (
            "linguistic" if "linguistic" in name else
            "dur" if "dur" in name else
            "pitch" if "pitch" in name else
            "variance" if "variance" in name else
            "acoustic" if "acoustic" in name else
            "vocoder"
        )
        return _Stage3StubSession(kind, recorded_calls)

    monkeypatch.setattr("onnxruntime.InferenceSession", fake_session_factory)


def test_voicemix_validation_and_weighted_spk_embed_synthesis(tmp_path, monkeypatch):
    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    vb_multi_dir = _write_fake_diffsinger_voicebank(
        tmp_path / "MultiVB",
        name="MultiSinger",
        speakers=["soprano", "alto"],
        mel_base="e",
    )
    vb_single_dir = _write_fake_diffsinger_voicebank(
        tmp_path / "SingleVB",
        name="SingleSinger",
        speakers=None,
        mel_base="e",
    )
    lib.import_path(vb_multi_dir)
    lib.import_path(vb_single_dir)

    vb_multi = next(vb for vb in lib.list_voicebanks() if vb.name == "MultiSinger")
    vb_single = next(vb for vb in lib.list_voicebanks() if vb.name == "SingleSinger")

    # 1. Validation & normalization semantics
    assert validate_speaker_mix(vb_multi, {"soprano": 3.0, "alto": 1.0}) == {
        "soprano": pytest.approx(0.75, abs=1e-6),
        "alto": pytest.approx(0.25, abs=1e-6),
    }
    assert validate_speaker_mix(vb_multi, {}) == {}
    with pytest.raises(ValueError, match="multi-speaker"):
        validate_speaker_mix(vb_single, {"solo": 1.0})
    with pytest.raises(ValueError, match="Unknown DiffSinger speaker"):
        validate_speaker_mix(vb_multi, {"tenor": 1.0})
    with pytest.raises(ValueError, match="non-negative"):
        validate_speaker_mix(vb_multi, {"soprano": -0.2, "alto": 1.0})
    with pytest.raises(ValueError, match="numeric"):
        validate_speaker_mix(vb_multi, {"soprano": True})  # type: ignore[dict-item]
    with pytest.raises(ValueError, match="positive weight"):
        validate_speaker_mix(vb_multi, {"soprano": 0.0, "alto": 0.0})

    # 2. Convex spk_embed synthesis check: soprano=1.0, alto=2.0 -> 0.7*1 + 0.3*2 = 1.3 vs 0.2*1 + 0.8*2 = 1.8
    recorded_calls: list[tuple[str, dict]] = []
    _install_stub_ort(monkeypatch, recorded_calls)
    engine = DiffSingerEngine(library=lib, force_cpu=True)

    proj = Project(bpm=120)
    track_a = Track(
        name="MixA",
        language="ja",
        vocal_engine="diffsinger",
        diffsinger_voicebank_id=vb_multi.id,
        diffsinger_speaker_mix={"soprano": 0.7, "alto": 0.3},
    )
    track_a.add_note(Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="さ"))
    proj.add_track(track_a)

    wav_a = tmp_path / "mix_a.wav"
    engine.synthesize(proj, track_a, wav_a, target_sample_rate=44100)
    ac_a = [f for k, f in recorded_calls if k == "acoustic"][-1]
    assert float(np.mean(ac_a["spk_embed"])) == pytest.approx(1.3, abs=1e-5)

    track_b = track_a.model_copy(deep=True)
    track_b.diffsinger_speaker_mix = {"soprano": 0.2, "alto": 0.8}
    wav_b = tmp_path / "mix_b.wav"
    engine.synthesize(proj, track_b, wav_b, target_sample_rate=44100)
    ac_b = [f for k, f in recorded_calls if k == "acoustic"][-1]
    assert float(np.mean(ac_b["spk_embed"])) == pytest.approx(1.8, abs=1e-5)

    audio_a, _ = sf.read(str(wav_a))
    audio_b, _ = sf.read(str(wav_b))
    assert np.mean(np.abs(audio_b - audio_a)) > 1e-3

    # 3. REST VoiceMix guards & strictness
    data = tmp_path / "app_data"
    store = ProjectStore(data / "projects")
    p_rest = store.create("REST VoiceMix")
    ds_track = p_rest.add_track(Track(name="DS", language="ja", vocal_engine="diffsinger", diffsinger_voicebank_id=vb_multi.id))
    ds_single_track = p_rest.add_track(Track(name="DSSingle", language="ja", vocal_engine="diffsinger", diffsinger_voicebank_id=vb_single.id))
    soulx_track = p_rest.add_track(Track(name="SoulX", language="zh", vocal_engine="soulx"))
    store.save(p_rest)

    monkeypatch.setattr(app_module, "DATA", data)
    monkeypatch.setattr(app_module, "store", store)
    rs = RenderService(store, data / "renders")
    rs.diffsinger_library = lib
    rs.diffsinger_engine = engine
    monkeypatch.setattr(app_module, "render_service", rs)
    client = TestClient(app_module.app)

    res_ok = client.post(
        f"/api/projects/{p_rest.id}/tracks/{ds_track.id}/diffsinger/voice-mix",
        json={"speaker_mix": {"soprano": 3.0, "alto": 1.0}},
    )
    assert res_ok.status_code == 200, res_ok.text
    assert res_ok.json()["diffsinger_speaker_mix"] == {"soprano": 0.75, "alto": 0.25}

    assert client.post(
        f"/api/projects/{p_rest.id}/tracks/{soulx_track.id}/diffsinger/voice-mix",
        json={"speaker_mix": {"soprano": 1.0}},
    ).status_code == 422
    assert client.post(
        f"/api/projects/{p_rest.id}/tracks/{ds_single_track.id}/diffsinger/voice-mix",
        json={"speaker_mix": {"solo": 1.0}},
    ).status_code == 422
    assert client.post(
        f"/api/projects/{p_rest.id}/tracks/{ds_track.id}/diffsinger/voice-mix",
        json={"speaker_mix": {"unknown": 1.0}},
    ).status_code == 422
    assert client.post(
        f"/api/projects/{p_rest.id}/tracks/{ds_track.id}/diffsinger/voice-mix",
        json={"speaker_mix": {"soprano": 1.0}, "bogus": 1},
    ).status_code == 422


def test_phoneme_timing_drag_locks_and_feeds_acoustic_durations(tmp_path, monkeypatch):
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    proj = store.create("Phoneme Drag")
    tr = proj.add_track(Track(name="Lead", language="ja", vocal_engine="diffsinger"))
    n1 = Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="さ")
    n2 = Note(
        start_ticks=480,
        duration_ticks=480,
        pitch=67,
        lyric="く",
        phonemes=[
            Phoneme(symbol="ja/k", start_ms=0.0, duration_ms=140.0, is_vowel=False, locked=True),
            Phoneme(symbol="ja/u", start_ms=140.0, duration_ms=360.0, is_vowel=True, locked=True),
        ],
    )
    tr.add_note(n1)
    tr.add_note(n2)
    store.save(proj)

    lib = DiffSingerLibrary(data_dir=data)
    vb_src = _write_fake_diffsinger_voicebank(tmp_path / "PhonemeVB", mel_base="e")
    lib.import_path(vb_src)
    recorded_calls: list[tuple[str, dict]] = []
    _install_stub_ort(monkeypatch, recorded_calls)

    monkeypatch.setattr(app_module, "DATA", data)
    monkeypatch.setattr(app_module, "store", store)
    rs = RenderService(store, data / "renders")
    rs.diffsinger_library = lib
    rs.diffsinger_engine = DiffSingerEngine(lib, force_cpu=True)
    monkeypatch.setattr(app_module, "render_service", rs)
    client = TestClient(app_module.app)

    # 1. apply-predicted-phonemes populates unlocked note n1 while preserving already-locked n2!
    apply_res = client.post(f"/api/projects/{proj.id}/tracks/{tr.id}/apply-predicted-phonemes", json={})
    assert apply_res.status_code == 200, apply_res.text
    assert apply_res.json()["updated_notes"] == 1
    p_after_apply = store.get(proj.id)
    tr_after_apply = p_after_apply.track(tr.id)
    assert len(tr_after_apply.notes[0].phonemes) == 2
    assert all(ph.locked is False for ph in tr_after_apply.notes[0].phonemes)
    assert tr_after_apply.notes[1].phonemes[0].duration_ms == pytest.approx(140.0)
    assert tr_after_apply.notes[1].phonemes[1].duration_ms == pytest.approx(360.0)

    hash_before_drag = vocal_render_input_hash(p_after_apply, tr_after_apply)

    # 2. Strict check + default lock=True + omitted item locked honoring request lock=False
    assert client.post(
        f"/api/projects/{proj.id}/tracks/{tr.id}/notes/{n1.id}/phoneme-timings",
        json={
            "timings": [{"symbol": "ja/s", "start_ms": 0, "duration_ms": 80, "is_vowel": False}],
            "unknown": 1,
        },
    ).status_code == 422

    unlocked_res = client.post(
        f"/api/projects/{proj.id}/tracks/{tr.id}/notes/{n1.id}/phoneme-timings",
        json={
            "timings": [
                {"symbol": "ja/s", "start_ms": 0.0, "duration_ms": 80.0, "is_vowel": False},
                {"symbol": "ja/a", "start_ms": 80.0, "duration_ms": 420.0, "is_vowel": True},
            ],
            "lock": False,
        },
    )
    assert unlocked_res.status_code == 200, unlocked_res.text
    assert all(ph["locked"] is False for ph in unlocked_res.json()["phonemes"])

    # Now drag n1 boundary and lock (request lock omitted -> defaults True, item locked omitted -> defaults True!)
    drag_res = client.post(
        f"/api/projects/{proj.id}/tracks/{tr.id}/notes/{n1.id}/phoneme-timings",
        json={
            "timings": [
                {"symbol": "ja/s", "start_ms": 0.0, "duration_ms": 60.0, "is_vowel": False},
                {"symbol": "ja/a", "start_ms": 60.0, "duration_ms": 440.0, "is_vowel": True},
            ],
        },
    )
    assert drag_res.status_code == 200, drag_res.text
    dragged_ph = drag_res.json()["phonemes"]
    assert all(ph["locked"] is True for ph in dragged_ph)
    assert dragged_ph[0]["duration_ms"] == pytest.approx(60.0)
    assert dragged_ph[1]["duration_ms"] == pytest.approx(440.0)

    p_dragged = store.get(proj.id)
    tr_dragged = p_dragged.track(tr.id)
    assert vocal_render_input_hash(p_dragged, tr_dragged) != hash_before_drag

    # Full saveProject round-trip must succeed for DiffSinger non-0ms vowel start,
    # while SoulX tracks remain strictly beat-anchored (HTTP 422)!
    put_ds = client.put(f"/api/projects/{proj.id}", json=p_dragged.model_dump(mode="json"))
    assert put_ds.status_code == 200, put_ds.text

    bad_soulx = p_dragged.model_copy(deep=True)
    sx_tr = Track(name="Strict SoulX", language="zh", vocal_engine="soulx")
    sx_tr.add_note(
        Note(
            start_ticks=0,
            duration_ticks=480,
            pitch=60,
            lyric="你",
            phonemes=[
                Phoneme(symbol="n", start_ms=0.0, duration_ms=50.0, is_vowel=False, locked=True),
                Phoneme(symbol="i", start_ms=50.0, duration_ms=430.0, is_vowel=True, locked=True),
            ],
        )
    )
    bad_soulx.add_track(sx_tr)
    put_sx = client.put(f"/api/projects/{proj.id}", json=bad_soulx.model_dump(mode="json"))
    assert put_sx.status_code == 422

    # 3. Synthesize with dragged phoneme boundaries: acoustic.onnx `durations` must keep edited ratios (~5 vs ~38 frames) rather than dur.onnx 50/50 split!
    recorded_calls.clear()
    out_wav = tmp_path / "dragged.wav"
    rs.diffsinger_engine.synthesize(p_dragged, tr_dragged, out_wav, target_sample_rate=44100)
    acoustic_feeds = next(f for k, f in recorded_calls if k == "acoustic")
    # Sequence: [SP(head), ja/s, ja/a, ja/k, ja/u, SP(tail)]
    durs = [int(v) for v in acoustic_feeds["durations"][0]]
    assert len(durs) == 6
    s_frames, a_frames, k_frames, u_frames = durs[1], durs[2], durs[3], durs[4]
    assert s_frames <= 7 and a_frames >= 35
    assert k_frames < u_frames  # preserved n2's 140ms / 360ms manual split too


def test_ustx_and_svp_full_roundtrip_and_invalid_svp(tmp_path, monkeypatch):
    proj = Project(
        title="Interop Stage 3",
        bpm=132.0,
        ppq=480,
        time_signature=TimeSignature(numerator=3, denominator=4),
        tempo_map=[TempoPoint(ticks=0, bpm=132.0), TempoPoint(ticks=960, bpm=144.0)],
        signature_map=[TimeSignaturePoint(bar=3, numerator=4, denominator=4)],
    )
    tr = Track(
        name="JP Lead",
        language="ja",
        color="#38d99a",
        vocal_engine="diffsinger",
        diffsinger_voicebank_id="CHiAKi",
        volume=0.9,
        pan=0.25,
    )
    tr.add_note(
        Note(
            start_ticks=0,
            duration_ticks=480,
            pitch=64,
            lyric="さ",
            vibrato=Vibrato(start_ratio=0.4, depth_cents=45.0, frequency_hz=5.8),
            phonemes=[
                Phoneme(symbol="s", start_ms=-12.5, duration_ms=90.0, is_vowel=False, locked=True),
                Phoneme(symbol="a", start_ms=77.5, duration_ms=360.0, is_vowel=True, locked=True),
            ],
        )
    )
    tr.add_note(Note(start_ticks=480, duration_ticks=480, pitch=67, lyric="く"))
    tr.automation.pitch_cents = [EnvelopePoint(ticks=0, value=0.0), EnvelopePoint(ticks=240, value=60.0)]
    tr.automation.dynamic = [EnvelopePoint(ticks=0, value=0.75)]
    tr.automation.air = [EnvelopePoint(ticks=0, value=0.85)]
    tr.automation.tension = [EnvelopePoint(ticks=0, value=0.8)]
    tr.automation.energy = [EnvelopePoint(ticks=0, value=0.7)]
    tr.automation.falsetto = [EnvelopePoint(ticks=0, value=0.9)]
    proj.add_track(tr)

    # 1. USTX DiffSinger curves + locked phoneme offset + singer fallback + ja auto-detection
    ustx_path = tmp_path / "roundtrip.ustx"
    export_ustx(proj, ustx_path)
    imp_ustx = import_ustx(ustx_path, title="Reimported USTX")
    ut = imp_ustx.tracks[0]
    assert ut.openutau_singer == "CHiAKi"
    assert ut.language == "ja"
    assert ut.notes[0].phonemes[0].locked is True
    assert ut.notes[0].phonemes[0].start_ms == pytest.approx(-12.5, abs=0.5)
    assert len(ut.automation.air) == 1 and ut.automation.air[0].value == pytest.approx(0.85, abs=1e-2)
    assert len(ut.automation.tension) == 1 and ut.automation.tension[0].value == pytest.approx(0.8, abs=1e-2)
    assert len(ut.automation.energy) == 1 and ut.automation.energy[0].value == pytest.approx(0.7, abs=1e-2)
    assert len(ut.automation.falsetto) == 1 and ut.automation.falsetto[0].value == pytest.approx(0.9, abs=1e-2)

    # 2. SVP full roundtrip (tempo, meter, vibrato, attributes.dur, curves, database.name, kana detection)
    svp_path = tmp_path / "roundtrip.svp"
    export_svp(proj, svp_path)
    imp_svp = import_svp(svp_path, title="Reimported SVP")
    assert imp_svp.bpm == pytest.approx(132.0)
    assert len(imp_svp.tempo_map) == 2 and imp_svp.tempo_map[1].bpm == pytest.approx(144.0)
    assert imp_svp.time_signature.numerator == 3 and imp_svp.time_signature.denominator == 4
    st = imp_svp.tracks[0]
    assert st.type == TrackType.VOCAL
    assert st.openutau_singer == "CHiAKi"
    assert st.language == "ja"
    assert st.pan == pytest.approx(0.25)
    assert len(st.notes) == 2
    assert st.notes[0].vibrato is not None and st.notes[0].vibrato.depth_cents == pytest.approx(45.0, abs=0.5)
    assert len(st.notes[0].phonemes) == 2 and st.notes[0].phonemes[0].locked is True
    assert st.notes[0].phonemes[1].duration_ms == pytest.approx(st.notes[0].phonemes[0].duration_ms * 4.0, rel=0.02)
    assert st.automation.pitch_cents[1].value == pytest.approx(60.0, abs=0.5)
    assert st.automation.dynamic[0].value == pytest.approx(0.75, abs=1e-2)
    assert st.automation.air[0].value == pytest.approx(0.85, abs=1e-2)
    assert st.automation.tension[0].value == pytest.approx(0.8, abs=1e-2)
    assert st.automation.falsetto[0].value == pytest.approx(0.9, abs=1e-2)

    # 3. REST /api/import/svp + error status checks
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    monkeypatch.setattr(app_module, "DATA", data)
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)

    good = client.post("/api/import/svp", files={"file": ("song.svp", svp_path.read_bytes(), "application/json")})
    assert good.status_code == 200, good.text
    assert good.json()["tracks"][0]["openutau_singer"] == "CHiAKi"

    bad_ext = client.post("/api/import/svp", files={"file": ("song.txt", b"{}", "text/plain")})
    assert bad_ext.status_code == 400
    bad_json = client.post("/api/import/svp", files={"file": ("broken.svp", b"{not-json", "application/json")})
    assert bad_json.status_code == 422


@pytest.mark.asyncio
async def test_cross_engine_full_chain_soulx_diffsinger_mcp_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    proj = store.create("Cross Engine Showcase")

    lib = DiffSingerLibrary(data_dir=data)
    vb_dir = _write_fake_diffsinger_voicebank(
        tmp_path / "CrossVB",
        name="CrossMulti",
        speakers=["voice1", "voice2"],
        mel_base="e",
    )
    lib.import_path(vb_dir)
    vb = lib.select_voicebank()

    ds_track = proj.add_track(
        Track(
            name="DS Vocal",
            language="ja",
            vocal_engine="diffsinger",
            diffsinger_voicebank_id=vb.id,
        )
    )
    ds_track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="さ"))
    ds_track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=67, lyric="く"))

    soulx_track = proj.add_track(
        Track(
            name="SoulX Vocal",
            language="zh",
            vocal_engine="soulx",
        )
    )
    soulx_track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))

    midi_track = proj.add_track(Track(name="Piano MIDI", type=TrackType.MIDI))
    midi_track.notes.append(Note(start_ticks=0, duration_ticks=960, pitch=48, lyric=""))
    store.save(proj)

    recorded_calls: list[tuple[str, dict]] = []
    _install_stub_ort(monkeypatch, recorded_calls)

    rs = RenderService(store, data / "renders")
    rs.diffsinger_library = lib
    rs.diffsinger_engine = DiffSingerEngine(lib, force_cpu=True)

    # MCP tools: set VoiceMix + apply predicted phonemes
    monkeypatch.setattr(mcp_module, "store", store)
    monkeypatch.setattr(mcp_module, "render_service", rs)
    mix_res = json.loads(mcp_module.set_diffsinger_voice_mix(proj.id, ds_track.id, {"voice1": 1.0, "voice2": 3.0}))
    assert mix_res["diffsinger_speaker_mix"] == {"voice1": 0.25, "voice2": 0.75}
    ph_res = json.loads(await mcp_module.apply_diffsinger_predicted_phonemes(proj.id, ds_track.id))
    assert ph_res["updated_notes"] == 2

    # Render both vocal tracks in the same project
    j_ds = rs.create_job(proj.id, RenderMode.SVS_SCORE, ds_track.id)
    done_ds = await rs.run_vocal_render(j_ds.id)
    assert done_ds.status == RenderJobStatus.COMPLETED
    assert done_ds.output_path and Path(done_ds.output_path).is_file()

    j_sx = rs.create_job(proj.id, RenderMode.SVS_SCORE, soulx_track.id)
    done_sx = await rs.run_vocal_render(j_sx.id)
    assert done_sx.status == RenderJobStatus.COMPLETED
    assert done_sx.output_path and Path(done_sx.output_path).is_file()

    # Verify USTX & SVP export + MCP import_svp_project + CLI import-svp
    loaded = store.get(proj.id)
    svp_out = tmp_path / "cross.svp"
    ustx_out = tmp_path / "cross.ustx"
    export_svp(loaded, svp_out)
    export_ustx(loaded, ustx_out)
    assert svp_out.is_file() and ustx_out.is_file()

    imported_mcp = json.loads(mcp_module.import_svp_project(str(svp_out), title="Cross MCP"))
    assert len(imported_mcp["tracks"]) >= 2

    cli_svp = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "import-svp", str(svp_out), "--title", "Cross CLI"],
        env={**dict(**app_module.os.environ), "BDF_STUDIO_DATA_DIR": str(data)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert cli_svp.returncode == 0, f"STDOUT: {cli_svp.stdout}\nSTDERR: {cli_svp.stderr}"
    assert json.loads(cli_svp.stdout)["title"] == "Cross CLI"

    cli_mix = subprocess.run(
        [
            sys.executable,
            "-m",
            "bdf_studio.cli",
            "diffsinger",
            "voice-mix",
            proj.id,
            ds_track.id,
            "--mix-json",
            '{"voice1": 4, "voice2": 1}',
        ],
        env={**dict(**app_module.os.environ), "BDF_STUDIO_DATA_DIR": str(data)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert cli_mix.returncode == 0, f"STDOUT: {cli_mix.stdout}\nSTDERR: {cli_mix.stderr}"
    assert json.loads(cli_mix.stdout)["diffsinger_speaker_mix"] == {"voice1": 0.8, "voice2": 0.2}


def test_ustx_and_svp_positive_phoneme_durations_and_language_roundtrip(tmp_path):
    from bdf_studio.core.models import Phoneme, VocalClip

    # Multi-track project verifying language + engine roundtrip through .ustx and positive phoneme durations
    proj = Project(title="Lang Roundtrip", bpm=120.0)

    en_track = proj.add_track(
        Track(
            name="EN Lead",
            language="en",
            vocal_engine="diffsinger",
            voice_id="zero-shot-reference",
        )
    )
    en_clip = VocalClip(name="Verse", start_ticks=0, duration_ticks=1920)
    en_track.vocal_clips = [en_clip]
    en_track.add_note(
        Note(
            start_ticks=0,
            duration_ticks=480,
            pitch=60,
            lyric="hello",
            clip_id=en_clip.id,
            phonemes=[
                Phoneme(symbol="hh", start_ms=0.0, duration_ms=110.0, is_vowel=False, locked=True),
                Phoneme(symbol="ah", start_ms=110.0, duration_ms=140.0, is_vowel=True, locked=True),
                Phoneme(symbol="l", start_ms=250.0, duration_ms=110.0, is_vowel=False, locked=False),
                Phoneme(symbol="ow", start_ms=360.0, duration_ms=140.0, is_vowel=True, locked=False),
            ],
        )
    )

    ja_track = proj.add_track(
        Track(
            name="JA Lead",
            language="ja",
            vocal_engine="diffsinger",
            voice_id="chiaki",
        )
    )
    ja_clip = VocalClip(name="Bridge", start_ticks=0, duration_ticks=960)
    ja_track.vocal_clips = [ja_clip]
    ja_track.add_note(
        Note(
            start_ticks=0,
            duration_ticks=480,
            pitch=64,
            lyric="さ",
            clip_id=ja_clip.id,
            phonemes=[
                Phoneme(symbol="s", start_ms=0.0, duration_ms=120.0, is_vowel=False, locked=True),
                Phoneme(symbol="a", start_ms=120.0, duration_ms=380.0, is_vowel=True, locked=True),
            ],
        )
    )

    ustx_path = tmp_path / "lang_roundtrip.ustx"
    svp_path = tmp_path / "lang_roundtrip.svp"
    export_ustx(proj, ustx_path)
    export_svp(proj, svp_path)

    re_ustx = import_ustx(ustx_path)
    assert re_ustx.tracks[0].language == "en"
    assert re_ustx.tracks[0].vocal_engine == "diffsinger"
    assert all(p.duration_ms > 0.0 for p in re_ustx.tracks[0].notes[0].phonemes)
    assert re_ustx.tracks[1].language == "ja"
    assert re_ustx.tracks[1].vocal_engine == "diffsinger"
    assert re_ustx.tracks[1].voice_id == "chiaki"
    assert all(p.duration_ms > 0.0 for p in re_ustx.tracks[1].notes[0].phonemes)

    re_svp = import_svp(svp_path)
    assert all(p.duration_ms > 0.0 for p in re_svp.tracks[0].notes[0].phonemes)

    # External .ustx without comment header infers English from Latin lyrics
    bare_ustx = tmp_path / "bare_en.ustx"
    bare_ustx.write_text(
        "\n".join([
            "name: Bare EN",
            "bpm: 120",
            "tracks:",
            "  - singer: TestSinger",
            "    phonemizer: OpenUtau.Core.DefaultPhonemizer",
            "voice_parts:",
            "  - name: Part1",
            "    track_no: 0",
            "    position: 0",
            "    notes:",
            "      - position: 0",
            "        duration: 480",
            "        tone: 60",
            "        lyric: love",
            "        phoneme_overrides:",
            "          - index: 0",
            "            phoneme: l",
            "            offset: -20.0",
            "          - index: 1",
            "            phoneme: ah",
            "          - index: 2",
            "            phoneme: v",
        ]),
        encoding="utf-8",
    )
    imported_bare = import_ustx(bare_ustx)
    assert imported_bare.tracks[0].language == "en"
    phs = imported_bare.tracks[0].notes[0].phonemes
    assert len(phs) == 3
    assert all(p.duration_ms > 0.0 for p in phs)
    assert any(p.is_vowel for p in phs)


def test_svp_trilingual_roundtrip_preserves_japanese_kanji_language(tmp_path: Path):
    proj = Project(title="SVP Language Roundtrip", bpm=120, ppq=480)
    for name, lang, lyric in (
        ("ZH Track", "zh", "落花"),
        ("JA Kanji Track", "ja", "桜"),
        ("EN Track", "en", "hello"),
        ("JA Mixed Track", "ja", "桜が咲く"),
        ("YUE Track", "yue", "你好"),
    ):
        proj.add_track(
            Track(
                name=name,
                type=TrackType.VOCAL,
                language=lang,
                vocal_engine="diffsinger",
                notes=[Note(start_ticks=0, duration_ticks=480, pitch=60, lyric=lyric)],
            )
        )

    svp_path = tmp_path / "trilingual.svp"
    export_svp(proj, svp_path)
    reimported = import_svp(svp_path)
    assert [t.language for t in reimported.tracks] == ["zh", "ja", "en", "ja", "yue"]

    # External .svp without explicit database.language infers ja for Kanji+Kana and Japanese phoneme cues
    bare_svp = tmp_path / "external_ja.svp"
    bare_payload = {
        "version": 153,
        "time": {"meter": [{"index": 0, "numerator": 4, "denominator": 4}], "tempo": [{"position": 0, "bpm": 120.0}]},
        "library": [],
        "tracks": [
            {
                "name": "External Kanji Kana",
                "mainGroup": {
                    "uuid": "g1",
                    "name": "External Kanji Kana",
                    "notes": [{"onset": 0, "duration": 705600000, "lyrics": "桜が", "pitch": 60, "attributes": {}}],
                    "parameters": {},
                },
                "mainRef": {"groupID": "g1", "database": {"name": "ExtDB"}},
            },
            {
                "name": "External Kanji Phoneme Cue",
                "mainGroup": {
                    "uuid": "g2",
                    "name": "External Kanji Phoneme Cue",
                    "notes": [
                        {
                            "onset": 0,
                            "duration": 705600000,
                            "lyrics": "縁",
                            "phonemes": "e N",
                            "pitch": 60,
                            "attributes": {},
                        }
                    ],
                    "parameters": {},
                },
                "mainRef": {"groupID": "g2", "database": {"name": "ExtDB"}},
            },
        ],
    }
    bare_svp.write_text(json.dumps(bare_payload), encoding="utf-8")
    ext_imported = import_svp(bare_svp)
    assert [t.language for t in ext_imported.tracks] == ["ja", "ja"]

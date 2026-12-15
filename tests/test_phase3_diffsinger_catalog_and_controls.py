"""Phase 3 tests: DiffSinger catalog, GM SoundFonts, ORT GPU/fallback, neural Gender, Bake & Modulation."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import onnxruntime as ort
import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image  # noqa: F401  (sanity check core runtime dependency)

import bdf_studio.cli as cli_module
import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.models import EnvelopePoint, Note, Project, Track
from bdf_studio.core.open_catalog import (
    DIFFSINGER_CATALOG,
    SOUNDFONT_CATALOG,
    CatalogInstaller,
    validate_https_download_url,
    validate_soundfont_header,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.render_fingerprint import vocal_render_input_hash
from bdf_studio.engines import diffsinger as ds_mod
from bdf_studio.engines import fluidsynth as fs_mod
from bdf_studio.engines.diffsinger import DiffSingerEngine
from bdf_studio.engines.vram import VRAMManager
from bdf_studio.exporters.ustx import export_ustx
from bdf_studio.importers.ustx import import_ustx
from bdf_studio.server.render_service import RenderService


def _write_minimal_bank(root: Path, *, use_gender: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "character.yaml").write_text(yaml.safe_dump({"name": "Phase3Singer"}), encoding="utf-8")
    (root / "phonemes.json").write_text(json.dumps({"SP": 0, "AP": 1, "zh/n": 2, "zh/a": 3}), encoding="utf-8")
    (root / "languages.json").write_text(json.dumps({"zh": 1}), encoding="utf-8")
    (root / "dsdict.yaml").write_text(
        yaml.safe_dump({"symbols": [{"symbol": "SP", "type": "vowel"}], "entries": [{"grapheme": "SP", "phonemes": ["SP"]}]}),
        encoding="utf-8",
    )
    (root / "dsdict-zh.yaml").write_text(
        yaml.safe_dump({
            "symbols": [{"symbol": "zh/n", "type": "nasal"}, {"symbol": "zh/a", "type": "vowel"}],
            "entries": [{"grapheme": "na", "phonemes": ["zh/n", "zh/a"]}],
        }),
        encoding="utf-8",
    )
    for model_name in ("acoustic.onnx", "linguistic.onnx", "dur.onnx", "pitch.onnx", "variance.onnx"):
        (root / model_name).write_bytes(b"FAKE_ONNX")
    voc_dir = root / "vocoder"
    voc_dir.mkdir(exist_ok=True)
    (voc_dir / "model.onnx").write_bytes(b"FAKE_VOC")
    (voc_dir / "vocoder.yaml").write_text(
        yaml.safe_dump({
            "name": "Phase3HifiGAN",
            "model": "model.onnx",
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 128,
            "mel_fmin": 40.0,
            "mel_fmax": 16000.0,
            "mel_base": "e",
            "mel_scale": "slaney",
            "pitch_controllable": True,
        }),
        encoding="utf-8",
    )
    (root / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "acoustic.onnx",
            "linguistic": "linguistic.onnx",
            "dur": "dur.onnx",
            "pitch": "pitch.onnx",
            "variance": "variance.onnx",
            "phonemes": "phonemes.json",
            "languages": "languages.json",
            "vocoder": "vocoder",
            "hidden_size": 16,
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 128,
            "mel_base": "e",
            "use_continuous_acceleration": True,
            "use_variable_depth": True,
            "use_key_shift_embed": use_gender,
            "augmentation_args": {"random_pitch_shifting": {"range": [-12.0, 12.0]}},
            "predict_dur": True,
        }),
        encoding="utf-8",
    )
    return root


class _Meta:
    def __init__(self, name: str, shape: list) -> None:
        self.name = name
        self.shape = shape


class _Phase3StubSession:
    def __init__(self, kind: str, recorded: list[tuple[str, dict]]) -> None:
        self.kind = kind
        self.recorded = recorded
        if kind == "linguistic":
            self._inputs = [_Meta("tokens", [1, "T"]), _Meta("languages", [1, "T"]), _Meta("word_div", [1, "W"]), _Meta("word_dur", [1, "W"]), _Meta("ph_dur", [1, "T"])]
            self._outputs = [_Meta("encoder_out", [1, "T", 16]), _Meta("x_masks", [1, "T"])]
        elif kind == "dur":
            self._inputs = [_Meta("encoder_out", [1, "T", 16]), _Meta("x_masks", [1, "T"]), _Meta("ph_midi", [1, "T"])]
            self._outputs = [_Meta("ph_dur_pred", [1, "T"])]
        elif kind == "pitch":
            self._inputs = [_Meta("encoder_out", [1, "T", 16]), _Meta("ph_dur", [1, "T"]), _Meta("note_midi", [1, "N"]), _Meta("note_dur", [1, "N"]), _Meta("pitch", [1, "F"]), _Meta("expr", [1, "F"]), _Meta("retake", [1, "F"]), _Meta("steps", [])]
            self._outputs = [_Meta("pitch_pred", [1, "F"])]
        elif kind == "variance":
            self._inputs = [_Meta("encoder_out", [1, "T", 16]), _Meta("ph_dur", [1, "T"]), _Meta("pitch", [1, "F"]), _Meta("retake", [1, "F", 2]), _Meta("steps", [])]
            self._outputs = []
        elif kind == "acoustic":
            self._inputs = [
                _Meta("tokens", [1, "T"]),
                _Meta("languages", [1, "T"]),
                _Meta("durations", [1, "T"]),
                _Meta("f0", [1, "F"]),
                _Meta("gender", [1, "F"]),
                _Meta("depth", []),
                _Meta("steps", [1]),
            ]
            self._outputs = [_Meta("mel", [1, "F", 128])]
        else:
            self._inputs = [_Meta("mel", [1, "F", 128]), _Meta("f0", [1, "F"])]
            self._outputs = [_Meta("waveform", [1, "S"])]

    def get_inputs(self):
        return self._inputs

    def get_outputs(self):
        return self._outputs

    def run(self, _outputs, feeds):
        self.recorded.append((self.kind, feeds))
        if self.kind == "linguistic":
            t_len = feeds["tokens"].shape[1]
            return [np.ones((1, t_len, 16), dtype=np.float32), np.ones((1, t_len), dtype=bool)]
        if self.kind == "dur":
            t_len = feeds["encoder_out"].shape[1]
            return [np.full((1, t_len), 10.0, dtype=np.float32)]
        if self.kind == "pitch":
            f_len = feeds["pitch"].shape[1]
            t = np.linspace(0.0, 2.0 * np.pi, f_len, dtype=np.float32)
            base_midi = float(feeds["note_midi"][0][0])
            # Sinusoidal deviation +/-0.6 semitone around base note pitch
            return [(base_midi + 0.6 * np.sin(t)).reshape(1, f_len).astype(np.float32)]
        if self.kind == "variance":
            return []
        if self.kind == "acoustic":
            f_len = feeds["f0"].shape[1]
            return [np.ones((1, f_len, 128), dtype=np.float32)]
        f0 = feeds["f0"].reshape(-1)
        phases = np.cumsum(np.repeat(f0, 512) / 44100.0)
        return [(0.25 * np.sin(2.0 * np.pi * phases)).reshape(1, -1).astype(np.float32)]


def test_open_catalog_listing_https_validation_sf2_checksum_and_locks(tmp_path, monkeypatch):
    assert any(item.id == "chiaki_v181" for item in DIFFSINGER_CATALOG)
    assert any(item.id == "generaluser_gs_1471" for item in SOUNDFONT_CATALOG)

    assert validate_https_download_url("https://huggingface.co/model.zip") == "https://huggingface.co/model.zip"
    for bad in ("http://example.com/a.zip", "file:///etc/passwd", "ftp://example.com/a.sf2", ""):
        with pytest.raises(ValueError):
            validate_https_download_url(bad)

    bad_sf2 = tmp_path / "html.sf2"
    bad_sf2.write_bytes(b"<html>404</html>")
    with pytest.raises(ValueError, match="RIFF/sfbk"):
        validate_soundfont_header(bad_sf2)

    data_dir = tmp_path / "data"

    def fake_downloader(_url: str, dst: Path, cb):
        payload = b"RIFF\x00\x00\x12\x00sfbkLIST" + b"\x00" * (1024 * 1024 + 64)
        dst.write_bytes(payload)
        if cb:
            cb(len(payload), len(payload))

    installer = CatalogInstaller(data_dir, downloader=fake_downloader)
    res = installer.install_item("generaluser_gs_1471")
    assert res["ok"] is True
    assert res["item"]["installed"] is True
    sf2_path = Path(res["install_path"])
    assert sf2_path.is_file() and sf2_path.name == "GeneralUser_GS.sf2"

    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data_dir))
    assert fs_mod.find_gm_soundfont() == str(sf2_path)

    # Checksum mismatch rejects bad chiaki_v181 download cleanly
    with pytest.raises(ValueError, match="SHA-256 verification failed"):
        installer.install_item("chiaki_v181")

    # Concurrent download guard rejects duplicate in-flight install
    installer._active_ids.add("chiaki_v181")
    try:
        with pytest.raises(RuntimeError, match="already in progress"):
            installer.install_item("chiaki_v181")
    finally:
        installer._active_ids.clear()


def test_diffsinger_gpu_providers_directml_options_and_cpu_fallback(tmp_path, monkeypatch):
    vb_root = _write_minimal_bank(tmp_path / "vbs" / "TestBank")
    lib = DiffSingerLibrary(data_dir=tmp_path / "data", voicebanks_dir=tmp_path / "vbs")
    vram = VRAMManager()
    evicted: list[str] = []
    vram.register_eviction_hook("soulx", lambda: evicted.append("soulx") or 1)
    engine = DiffSingerEngine(lib, vram=vram)

    monkeypatch.setattr(ds_mod.ort, "get_available_providers", lambda: ["CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider"])
    monkeypatch.delenv("BDF_STUDIO_DIFFSINGER_CPU", raising=False)
    monkeypatch.delenv("BDF_STUDIO_DIFFSINGER_CPU", raising=False)
    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PROVIDER", "auto")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    assert engine._providers() == ("CUDAExecutionProvider", "CPUExecutionProvider")

    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    assert engine._providers() == ("DmlExecutionProvider", "CPUExecutionProvider")

    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PROVIDER", "cpu")
    assert engine._providers() == ("CPUExecutionProvider",)

    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PROVIDER", "dml")
    assert engine._providers() == ("DmlExecutionProvider", "CPUExecutionProvider")

    dml_opts = engine._make_session_options("DmlExecutionProvider")
    assert dml_opts.enable_mem_pattern is False
    assert dml_opts.execution_mode == ort.ExecutionMode.ORT_SEQUENTIAL

    attempts: list[list[str]] = []

    def fail_dml_once(path, *, sess_options=None, providers=None):  # noqa: ARG001
        attempts.append(list(providers or []))
        if providers and providers[0] == "DmlExecutionProvider":
            raise RuntimeError("DirectML adapter unavailable")
        return _Phase3StubSession("acoustic", [])

    monkeypatch.setattr(ds_mod.ort, "InferenceSession", fail_dml_once)
    sess = engine._get_session(vb_root / "acoustic.onnx")
    assert isinstance(sess, _Phase3StubSession)
    assert attempts == [["DmlExecutionProvider", "CPUExecutionProvider"], ["CPUExecutionProvider"]]
    assert "soulx" in evicted
    assert engine._failed_gpu_provider == "DmlExecutionProvider"
    status = engine.status()
    assert status["active_provider"] == "CPUExecutionProvider"
    assert status["gpu_accelerated"] is False
    assert "DirectML adapter unavailable" in status["last_fallback_reason"]
    # Subsequent call remembers _failed_gpu_provider and skips DmlExecutionProvider
    assert engine._providers() == ("CPUExecutionProvider",)


def test_diffsinger_gender_ustx_roundtrip_and_fingerprint_parity(tmp_path, monkeypatch):
    _write_minimal_bank(tmp_path / "vbs" / "GenderBank")
    lib = DiffSingerLibrary(data_dir=tmp_path / "data", voicebanks_dir=tmp_path / "vbs")
    engine = DiffSingerEngine(lib)
    recorded: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        ds_mod.ort,
        "InferenceSession",
        lambda p, **kw: _Phase3StubSession(
            "linguistic" if "linguistic" in Path(p).name else
            "dur" if "dur" in Path(p).name else
            "pitch" if "pitch" in Path(p).name else
            "variance" if "variance" in Path(p).name else
            "acoustic" if "acoustic" in Path(p).name else "vocoder",
            recorded,
        ),
    )

    proj = Project(bpm=120)
    tr = proj.add_track(Track(name="Singer", language="zh", vocal_engine="diffsinger", diffsinger_voicebank_id="GenderBank"))
    tr.add_note(Note(start_ticks=0, duration_ticks=480, pitch=62, lyric="那"))

    # Bright (gender=0.0 -> GENC=-100 -> tensor +1.0) vs deep (gender=1.0 -> GENC=+100 -> tensor -1.0)
    for g_val, expected_sign in ((0.0, 1.0), (0.5, 0.0), (1.0, -1.0)):
        recorded.clear()
        tr.automation.gender = [EnvelopePoint(ticks=0, value=g_val)]
        res = engine.synthesize(proj, tr, tmp_path / f"gender_{g_val}.wav")
        assert "gender" in res.neural_channels
        ac_feeds = next(feeds for kind, feeds in recorded if kind == "acoustic")
        mean_gender = float(np.mean(ac_feeds["gender"]))
        assert abs(mean_gender - expected_sign) < 1e-4

    # USTX export <-> import genc round-trip
    tr.automation.gender = [EnvelopePoint(ticks=0, value=0.2), EnvelopePoint(ticks=480, value=0.8)]
    ustx_path = tmp_path / "gender_roundtrip.ustx"
    export_ustx(proj, ustx_path)
    imported = import_ustx(ustx_path)
    imp_gender = imported.tracks[0].automation.gender
    assert len(imp_gender) == 2
    assert abs(imp_gender[0].value - 0.2) < 1e-3
    assert abs(imp_gender[1].value - 0.8) < 1e-3

    # Legacy fingerprint backward-compatibility when gender is empty
    clean_tr = tr.model_copy(deep=True)
    clean_tr.automation.gender = []
    base_hash = vocal_render_input_hash(proj, clean_tr)
    gender_tr = tr.model_copy(deep=True)
    assert vocal_render_input_hash(proj, gender_tr) != base_hash

    # Cross-check exact TypeScript renderFingerprint.ts parity
    frontend_dir = Path(__file__).resolve().parents[1] / "frontend"
    tsc_bin = frontend_dir / "node_modules" / "typescript" / "bin" / "tsc"
    if tsc_bin.exists():
        payload = json.dumps({
            "project": proj.model_dump(mode="json"),
            "clean_tr": clean_tr.model_dump(mode="json"),
            "gender_tr": gender_tr.model_dump(mode="json"),
        })
        node_script = (
            "const fs=require('fs'), os=require('os'), path=require('path'), {execFileSync}=require('child_process');"
            "const out=fs.mkdtempSync(path.join(os.tmpdir(),'ds-gen-fp-'));"
            "try{execFileSync(process.execPath,['node_modules/typescript/bin/tsc','src/renderFingerprint.ts','--outDir',out,'--module','commonjs','--target','es2020','--skipLibCheck','--ignoreConfig'],{stdio:'pipe'});"
            "const {vocalRenderInputHash}=require(path.join(out,'renderFingerprint.js'));"
            f"const d={payload};"
            "console.log(JSON.stringify({clean:vocalRenderInputHash({...d.project,tracks:[d.clean_tr]},d.clean_tr),gender:vocalRenderInputHash({...d.project,tracks:[d.gender_tr]},d.gender_tr)}));"
            "}finally{fs.rmSync(out,{recursive:true,force:true});}"
        )
        proc = subprocess.run(["node", "-e", node_script], cwd=frontend_dir, capture_output=True, text=True, check=True)
        ts_hashes = json.loads(proc.stdout.strip())
        assert ts_hashes["clean"] == base_hash
        assert ts_hashes["gender"] != base_hash


def test_diffsinger_pitch_modulation_bake_partial_recalc_rest_cli_mcp(tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    bank_src = _write_minimal_bank(tmp_path / "ModBankSrc")

    store = ProjectStore(data / "projects")
    rs = RenderService(store, data / "renders")
    imported_vb = rs.diffsinger_library.import_path(bank_src)
    vb_id = (imported_vb.get("item") or {}).get("id") or rs.diffsinger_library.list_voicebanks()[0].id

    proj = store.create("Mod & Bake")
    tr = proj.add_track(Track(name="Lead", language="zh", vocal_engine="diffsinger", diffsinger_voicebank_id=vb_id))
    tr.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="那", pitch_modulation=0.0))
    tr.add_note(Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="那", pitch_modulation=1.7))
    # Pre-existing pitch point outside second note range [480, 960] should survive partial bake
    tr.automation.pitch_cents = [EnvelopePoint(ticks=100, value=75.0, curve="linear", voiced=True)]
    store.save(proj)

    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data))
    monkeypatch.setattr(app_module, "DATA", data)
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "render_service", rs)
    monkeypatch.setattr(mcp_module, "store", store)
    monkeypatch.setattr(mcp_module, "render_service", rs)

    recorded: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        ds_mod.ort,
        "InferenceSession",
        lambda p, **kw: _Phase3StubSession(
            "linguistic" if "linguistic" in Path(p).name else
            "dur" if "dur" in Path(p).name else
            "pitch" if "pitch" in Path(p).name else
            "variance" if "variance" in Path(p).name else
            "acoustic" if "acoustic" in Path(p).name else "vocoder",
            recorded,
        ),
    )

    # Verify Modulation scaling: first half (pitch_modulation=0.0) flattens to 60.0; second half (1.7) amplifies
    pred = rs.predict_vocal_ai_pitch(proj.id, tr.id, voicebank_id=vb_id, steps=4)
    times = np.asarray(pred["times"], dtype=np.float32)
    midis = np.asarray(pred["pitch_midi"], dtype=np.float32)
    note1_vals = midis[(times >= 0.05) & (times <= 0.45)]
    note2_vals = midis[(times >= 0.55) & (times <= 0.95)]
    assert np.max(np.abs(note1_vals - 60.0)) < 1e-4
    assert np.max(np.abs(note2_vals - 60.0)) > 0.7

    # Partial selection recalculate & bake [480, 960] preserves existing tick=100 point
    client = TestClient(app_module.app)
    assert client.post(f"/api/projects/{proj.id}/tracks/{tr.id}/bake-predicted-pitch", json={"unknown": 1}).status_code == 422
    bake_resp = client.post(
        f"/api/projects/{proj.id}/tracks/{tr.id}/bake-predicted-pitch",
        json={"start_ticks": 480, "end_ticks": 960, "recalculate": True, "sample_step_ms": 40.0},
    )
    assert bake_resp.status_code == 200
    bake_body = bake_resp.json()
    assert bake_body["baked_points"] >= 2
    saved_pts = store.get(proj.id).track(tr.id).active_vocal_automation().pitch_cents
    assert any(pt.ticks == 100 and abs(pt.value - 75.0) < 1e-4 for pt in saved_pts)
    assert any(480 <= pt.ticks <= 960 and pt.absolute_pitch is not None for pt in saved_pts)

    # SoundFonts & DiffSinger catalog REST/CLI/MCP parity
    sf_resp = client.get("/api/system/soundfonts")
    assert sf_resp.status_code == 200 and len(sf_resp.json()["catalog"]) == len(SOUNDFONT_CATALOG)
    cat_resp = client.get("/api/diffsinger/catalog")
    assert cat_resp.status_code == 200 and any(i["id"] == "chiaki_v181" for i in cat_resp.json()["items"])

    capsys.readouterr()
    cli_module.main(["soundfont", "list"])
    sf_cli = json.loads(capsys.readouterr().out)
    assert any(item["id"] == "generaluser_gs_1471" for item in sf_cli["catalog"])

    cli_module.main(["diffsinger", "catalog"])
    ds_cli = json.loads(capsys.readouterr().out)
    assert any(item["id"] == "chiaki_v181" for item in ds_cli["items"])

    mcp_sf = json.loads(mcp_module.list_soundfont_catalog())
    assert len(mcp_sf["catalog"]) == len(SOUNDFONT_CATALOG)
    mcp_ds = json.loads(mcp_module.list_diffsinger_catalog())
    assert any(item["id"] == "chiaki_v181" for item in mcp_ds["items"])

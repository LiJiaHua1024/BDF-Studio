"""Phase 3 tests: DiffSinger catalog, GM SoundFonts, ORT GPU/fallback, neural Gender, Bake & Modulation."""
from __future__ import annotations

import dataclasses
import hashlib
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
import bdf_studio.core.open_catalog as catalog_mod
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
    ds_ids = {item.id: item for item in DIFFSINGER_CATALOG}
    sf_ids = {item.id: item for item in SOUNDFONT_CATALOG}
    assert {"chiaki_v181", "qixuan_v270", "keiro_v170", "nishiren_v21"}.issubset(ds_ids)
    assert {"chiaki_vocoder_2026_12_1", "openvpi_pc_nsf_hifigan_2025_02", "openvpi_nsf_hifigan_2024_02"}.issubset(ds_ids)
    assert {"generaluser_gs_1471", "fluidr3_gm"}.issubset(sf_ids)
    assert ds_ids["chiaki_vocoder_2026_12_1"].license == "Apache-2.0"
    assert ds_ids["openvpi_pc_nsf_hifigan_2025_02"].license == "CC BY-NC-SA 4.0"
    assert ds_ids["openvpi_nsf_hifigan_2024_02"].license == "CC BY-NC-SA 4.0"

    for item in DIFFSINGER_CATALOG + SOUNDFONT_CATALOG:
        assert validate_https_download_url(item.url) == item.url
        assert len(item.sha256) == 64 and all(ch in "0123456789abcdef" for ch in item.sha256)
        assert item.license.strip()

    assert validate_https_download_url("https://huggingface.co/model.zip") == "https://huggingface.co/model.zip"
    for bad in ("http://example.com/a.zip", "file:///etc/passwd", "ftp://example.com/a.sf2", ""):
        with pytest.raises(ValueError):
            validate_https_download_url(bad)

    bad_sf2 = tmp_path / "html.sf2"
    bad_sf2.write_bytes(b"<html>404</html>")
    with pytest.raises(ValueError, match="RIFF/sfbk"):
        validate_soundfont_header(bad_sf2)

    data_dir = tmp_path / "data"
    payload = b"RIFF\x00\x00\x12\x00sfbkLIST" + b"\x00" * (1024 * 1024 + 64)

    def fake_downloader(_url: str, dst: Path, cb):
        dst.write_bytes(payload)
        if cb:
            cb(len(payload), len(payload))

    installer = CatalogInstaller(data_dir, downloader=fake_downloader)
    with pytest.raises(ValueError, match="SHA-256 verification failed"):
        installer.install_item("generaluser_gs_1471")

    patched_sf2 = dataclasses.replace(
        catalog_mod._ALL_CATALOG_ITEMS["generaluser_gs_1471"],
        sha256=hashlib.sha256(payload).hexdigest(),
    )
    monkeypatch.setitem(catalog_mod._ALL_CATALOG_ITEMS, "generaluser_gs_1471", patched_sf2)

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
    monkeypatch.setattr(ds_mod, "has_hardware_directml_adapter", lambda: True)
    monkeypatch.setattr(ds_mod, "preferred_directml_device_id", lambda: None)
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


def test_diffsinger_multilayout_lunai_nishiren_and_standalone_vocoder_preference(tmp_path):
    lib = DiffSingerLibrary(data_dir=tmp_path)

    # 1. LUNAI configs/ layout (Keiro-style)
    lunai = lib.voicebanks_dir / "Keiro_Revenant_v170"
    (lunai / "configs" / "dsdur").mkdir(parents=True)
    (lunai / "configs" / "dsvocoder").mkdir(parents=True)
    (lunai / "configs" / "embeds").mkdir(parents=True)
    (lunai / "files").mkdir(parents=True)
    (lunai / "tgm_hifigan").mkdir(parents=True)
    (lunai / "files" / "acoustic.onnx").write_bytes(b"ONNX")
    (lunai / "files" / "phonemes.json").write_text(json.dumps({"SP": 0, "AP": 1, "en/s": 2}), encoding="utf-8")
    (lunai / "files" / "languages.json").write_text(json.dumps({"en": 1}), encoding="utf-8")
    (lunai / "files" / "dur.onnx").write_bytes(b"ONNX")
    (lunai / "files" / "linguistic-dur.onnx").write_bytes(b"ONNX")
    (lunai / "tgm_hifigan" / "tgm_hifigan_v110.onnx").write_bytes(b"VOC")
    (lunai / "configs" / "embeds" / "standard.emb").write_bytes(b"\x00" * 64)
    (lunai / "configs" / "embeds" / "solid.emb").write_bytes(b"\x00" * 64)
    (lunai / "configs" / "character.yaml").write_text(yaml.safe_dump({"name": "Keiro Revenant v170"}), encoding="utf-8")
    (lunai / "configs" / "dsvocoder" / "vocoder.yaml").write_text(
        yaml.safe_dump({
            "name": "tgm_hifigan_v110",
            "model": "../../tgm_hifigan/tgm_hifigan_v110.onnx",
            "sample_rate": 44100,
            "hop_size": 512,
            "num_mel_bins": 128,
            "mel_base": "e",
        }),
        encoding="utf-8",
    )
    (lunai / "configs" / "dsdur" / "dsdict-en.yaml").write_text("entries: []\n", encoding="utf-8")
    (lunai / "configs" / "dsdur" / "dsconfig.yaml").write_text(
        yaml.safe_dump({"dur": "../../files/dur.onnx", "linguistic": "../../files/linguistic-dur.onnx"}),
        encoding="utf-8",
    )
    (lunai / "configs" / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "../files/acoustic.onnx",
            "phonemes": "../files/phonemes.json",
            "languages": "../files/languages.json",
            "vocoder": "dsvocoder",
            "sample_rate": 44100,
            "hop_size": 512,
            "num_mel_bins": 128,
            "mel_base": "e",
            "speakers": ["embeds/standard", "embeds/solid"],
        }),
        encoding="utf-8",
    )

    # 2. Nishiren layout (dsvocoder with named vocoder ref + flow dsdict)
    nish = lib.voicebanks_dir / "Nishiren.Diffsinger.v2.1"
    (nish / "dsmain" / "embeds").mkdir(parents=True)
    (nish / "dsdur").mkdir(parents=True)
    (nish / "dsvocoder").mkdir(parents=True)
    (nish / "dsmain" / "acoustic.onnx").write_bytes(b"ONNX")
    (nish / "dsmain" / "phonemes.json").write_text(json.dumps({"SP": 0, "zh/a": 1}), encoding="utf-8")
    (nish / "dsmain" / "languages.json").write_text(json.dumps({"zh": 1}), encoding="utf-8")
    (nish / "dsmain" / "embeds" / "Power.emb").write_bytes(b"\x00" * 64)
    (nish / "dsmain" / "embeds" / "Soft.emb").write_bytes(b"\x00" * 64)
    (nish / "dsvocoder" / "vocoder.onnx").write_bytes(b"VOC")
    (nish / "dsvocoder" / "vocoder.yaml").write_text(
        yaml.safe_dump({
            "name": "gda_pc-hifigan",
            "model": "vocoder.onnx",
            "sample_rate": 44100,
            "hop_size": 512,
            "num_mel_bins": 128,
            "mel_base": "e",
        }),
        encoding="utf-8",
    )
    (nish / "dsdur" / "dsdict-zh.yaml").write_text("- {grapheme: SP, phonemes: [SP]}\n", encoding="utf-8")
    (nish / "character.yaml").write_text(yaml.safe_dump({"name": "Nishiren DS v2.1"}), encoding="utf-8")
    (nish / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "dsmain/acoustic.onnx",
            "phonemes": "dsmain/phonemes.json",
            "languages": "dsmain/languages.json",
            "vocoder": "gda_pc-hifigan",
            "sample_rate": 44100,
            "hop_size": 512,
            "num_mel_bins": 128,
            "mel_base": "e",
            "speakers": ["dsmain/embeds/Power", "dsmain/embeds/Soft"],
        }),
        encoding="utf-8",
    )

    # 3. Standalone bank without bundled vocoder + standalone pc_nsf_hifigan
    _write_minimal_bank(lib.voicebanks_dir / "Qixuan_v2.7.0_DiffSinger_OpenUtau")
    # Remove its bundled vocoder to verify standalone wins over Nishiren's bundled gda_pc-hifigan
    for p in (lib.voicebanks_dir / "Qixuan_v2.7.0_DiffSinger_OpenUtau" / "vocoder").iterdir():
        p.unlink()
    (lib.voicebanks_dir / "Qixuan_v2.7.0_DiffSinger_OpenUtau" / "vocoder").rmdir()
    stand_voc = lib.vocoders_dir / "pc_nsf_hifigan_44.1k_hop512_128bin_2025.02"
    stand_voc.mkdir(parents=True)
    (stand_voc / "pc_nsf_hifigan.onnx").write_bytes(b"VOC")
    (stand_voc / "vocoder.yaml").write_text(
        yaml.safe_dump({
            "name": "pc_nsf_hifigan_44.1k_hop512_128bin_2025.02",
            "model": "pc_nsf_hifigan.onnx",
            "sample_rate": 44100,
            "hop_size": 512,
            "num_mel_bins": 128,
            "mel_base": "e",
        }),
        encoding="utf-8",
    )

    banks = {b.name: b for b in lib.list_voicebanks()}
    assert "Keiro Revenant v170" in banks
    assert "(configs)" not in banks["Keiro Revenant v170"].name
    assert banks["Keiro Revenant v170"].speakers == ["standard", "solid"]
    assert banks["Keiro Revenant v170"].has_dur is True
    assert "en" in banks["Keiro Revenant v170"].languages
    assert lib.resolve_vocoder_for_voicebank(banks["Keiro Revenant v170"]).name == "tgm_hifigan_v110"

    assert banks["Nishiren DS v2.1"].speakers == ["Power", "Soft"]
    assert "zh" in banks["Nishiren DS v2.1"].languages
    assert lib.resolve_vocoder_for_voicebank(banks["Nishiren DS v2.1"]).name == "gda_pc-hifigan"

    qixuan_vb = banks["Phase3Singer"]
    assert qixuan_vb.bundled_vocoder_id is None
    assert lib.resolve_vocoder_for_voicebank(qixuan_vb).source == "standalone"


def test_open_catalog_installed_isolation_all_items(tmp_path):
    lib = DiffSingerLibrary(data_dir=tmp_path)
    stand_voc = lib.vocoders_dir / "pc_nsf_hifigan_44.1k_hop512_128bin_2025.02"
    stand_voc.mkdir(parents=True)
    (stand_voc / "model.onnx").write_bytes(b"VOC")
    (stand_voc / "vocoder.yaml").write_text(
        yaml.safe_dump({"name": "pc_nsf_hifigan_44.1k_hop512_128bin_2025.02", "model": "model.onnx", "sample_rate": 44100, "hop_size": 512, "num_mel_bins": 128}),
        encoding="utf-8",
    )
    for folder in ("Qixuan_v2.7.0_DiffSinger_OpenUtau", "Keiro_Revenant_v170", "Nishiren.Diffsinger.v2.1"):
        _write_minimal_bank(lib.voicebanks_dir / folder)
        ((lib.voicebanks_dir / folder) / "character.yaml").write_text(yaml.safe_dump({"name": folder}), encoding="utf-8")

    installer = CatalogInstaller(tmp_path, diffsinger_library=lib)
    items = {entry["id"]: entry for entry in installer.list_diffsinger_catalog()}
    assert items["openvpi_pc_nsf_hifigan_2025_02"]["installed"] is True
    assert items["openvpi_nsf_hifigan_2024_02"]["installed"] is False
    assert items["chiaki_vocoder_2026_12_1"]["installed"] is False
    assert items["qixuan_v270"]["installed"] is True
    assert items["keiro_v170"]["installed"] is True
    assert items["nishiren_v21"]["installed"] is True
    assert items["chiaki_v181"]["installed"] is False


def test_diffsinger_dsdict_fast_stream_flow_fallback_and_lazy_default(tmp_path):
    from bdf_studio.engines import diffsinger_phonemes as dp

    dp._RESOURCES_CACHE.clear()
    vb_root = tmp_path / "fast_bank"
    (vb_root / "dsdur").mkdir(parents=True)
    (vb_root / "dspitch").mkdir(parents=True)
    (vb_root / "phonemes.json").write_text(
        json.dumps({"SP": 0, "AP": 1, "zh/w": 2, "zh/an": 3, "zh/wan": 4, "en/s": 5, "en/k": 6, "en/ay": 7}),
        encoding="utf-8",
    )
    (vb_root / "languages.json").write_text(json.dumps({"zh": 1, "en": 2}), encoding="utf-8")
    (vb_root / "acoustic.onnx").write_bytes(b"ONNX")
    (vb_root / "dur.onnx").write_bytes(b"ONNX")
    (vb_root / "pitch.onnx").write_bytes(b"ONNX")
    (vb_root / "dsdur" / "dsconfig.yaml").write_text(yaml.safe_dump({"dur": "../dur.onnx"}), encoding="utf-8")
    (vb_root / "dspitch" / "dsconfig.yaml").write_text(yaml.safe_dump({"pitch": "../pitch.onnx"}), encoding="utf-8")
    (vb_root / "dsconfig.yaml").write_text(
        yaml.safe_dump({"acoustic": "acoustic.onnx", "phonemes": "phonemes.json", "languages": "languages.json"}),
        encoding="utf-8",
    )
    (vb_root / "dsdur" / "dsdict-zh.yaml").write_text(
        "symbols:\n"
        "- symbol: 'zh/w'\n"
        "  type: semivowel\n"
        "- symbol: zh/an\n"
        "  type: vowel\n"
        "entries:\n"
        "- grapheme: zh/wan\n"
        "  phonemes:\n"
        "  - zh/w\n"
        "  - zh/an\n"
        "replacements:\n"
        "- from: zh/w_old\n"
        "  to: zh/w\n",
        encoding="utf-8",
    )
    (vb_root / "dsdur" / "dsdict-en.yaml").write_text(
        "symbols:\n- {symbol: en/ay, type: vowel}\nentries:\n- {grapheme: sky, phonemes: [en/s, en/k, en/ay]}\n",
        encoding="utf-8",
    )
    # Oversized default dsdict.yaml (>256 KiB) must be deferred when language-specific dsdicts exist
    big_filler = "".join(f"- grapheme: g{i}\n  phonemes:\n  - SP\n" for i in range(9000))
    (vb_root / "dsdur" / "dsdict.yaml").write_text("entries:\n" + big_filler, encoding="utf-8")
    assert (vb_root / "dsdur" / "dsdict.yaml").stat().st_size > dp._DEFAULT_EAGER_MAX_BYTES
    (vb_root / "dspitch" / "dsdict.yaml").write_text(
        "symbols:\n- symbol: zh/wan\n  type: vowel\nentries: []\n",
        encoding="utf-8",
    )

    lib = DiffSingerLibrary(voicebanks_dir=tmp_path, vocoders_dir=tmp_path / "vocs")
    vb = lib.get_voicebank("fast_bank")
    res = dp.load_voicebank_phoneme_resources(vb)

    assert "default" in res.pending_dsdict_files
    assert "default" not in res._loaded_langs
    assert res.symbol_types.get("zh/wan") == "vowel"

    assert dp._merge_dsdict_fast(res, "zh", vb_root / "dsdur" / "dsdict-zh.yaml") is True
    assert dp._resolve_mandarin_char("晚", res) == ["zh/w", "zh/an"]
    assert res.replacements_by_lang["zh"]["zh/w_old"] == "zh/w"

    assert dp._merge_dsdict_fast(res, "en", vb_root / "dsdur" / "dsdict-en.yaml") is False
    assert dp._resolve_english_word("sky", res) == ["en/s", "en/k", "en/ay"]

    # Oversized default loads cleanly if explicitly requested
    res.ensure_language_loaded("default")
    assert "g0" in res.entries_by_lang["default"]


def test_render_service_auto_vocal_engine_prefers_diffsinger_when_soulx_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "0")
    monkeypatch.setenv("BDF_STUDIO_SOULX_REPO", str(tmp_path / "missing_soulx"))
    vb_root = _write_minimal_bank(tmp_path / "diffsinger" / "voicebanks" / "Phase3Singer")

    store = ProjectStore(tmp_path / "projects")
    proj = store.create("AutoRoute")
    proj.tracks.append(Track(name="Lead Vocal", type="vocal", language="zh", vocal_engine="auto", notes=[Note(start_ticks=480, duration_ticks=480, pitch=60, lyric="na")]))
    svc = RenderService(store, tmp_path / "renders")
    svc.diffsinger_engine = DiffSingerEngine(DiffSingerLibrary(voicebanks_dir=vb_root.parent, vocoders_dir=tmp_path / "diffsinger" / "vocoders"), data_dir=tmp_path, force_cpu=True)

    assert svc.fixture_mode is False
    assert svc.vocal_engine.availability_error() is not None
    assert svc.diffsinger_engine.availability_error(language="zh") is None
    assert svc._resolve_track_vocal_engine(proj.tracks[0]) == ("diffsinger", None)

    # Fixture mode and stub engines without availability_error keep existing default
    svc.fixture_mode = True
    assert svc._resolve_track_vocal_engine(proj.tracks[0]) == ("soulx", None)

    class _StubVocalEngine:
        pass

    svc.fixture_mode = False
    svc.vocal_engine = _StubVocalEngine()
    assert svc._resolve_track_vocal_engine(proj.tracks[0]) == ("soulx", None)


def test_auto_engine_reports_diffsinger_setup_when_no_engine_is_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "0")
    monkeypatch.setenv("BDF_STUDIO_SOULX_REPO", str(tmp_path / "missing_soulx"))
    store = ProjectStore(tmp_path / "projects")
    project = store.create("NoEngine")
    project.tracks.append(Track(name="Lead", type="vocal", language="ja", notes=[Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="na")]))
    service = RenderService(store, tmp_path / "renders")
    library = DiffSingerLibrary(voicebanks_dir=tmp_path / "no-banks", vocoders_dir=tmp_path / "no-vocoders")
    service.diffsinger_engine = DiffSingerEngine(library, data_dir=tmp_path, force_cpu=True)

    assert service._resolve_track_vocal_engine(project.tracks[0]) == ("diffsinger", None)
    assert "bdf-tool diffsinger install" in service.diffsinger_engine.availability_error(language="ja")

    # An explicit choice of SoulX is still honoured.
    project.tracks[0].vocal_engine = "soulx"
    assert service._resolve_track_vocal_engine(project.tracks[0]) == ("soulx", None)

from __future__ import annotations

import io
import json
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
import yaml
from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
from bdf_studio.core.diffsinger_library import DiffSingerLibrary, is_vocoder_compatible
from bdf_studio.core.models import (
    EnvelopePoint,
    Note,
    Phoneme,
    Project,
    RenderJobStatus,
    RenderMode,
    Track,
    TrackType,
)
from bdf_studio.core.phonemes import japanese_moras, japanese_tokens
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.render_fingerprint import vocal_render_input_hash
from bdf_studio.core.runtime_diagnostics import collect_runtime_diagnostics
from bdf_studio.engines.diffsinger import DiffSingerEngine
from bdf_studio.engines.diffsinger_phonemes import (
    load_voicebank_phoneme_resources,
    resolve_note_diffsinger_phonemes,
)
from bdf_studio.engines.vram import VRAMManager
from bdf_studio.server.render_service import RenderService


def _write_fake_diffsinger_voicebank(
    root: Path,
    *,
    name: str = "TestSinger",
    include_vocoder: bool = True,
    speakers: list[str] | None = None,
    mel_base: str = "10",
    use_breathiness: bool = True,
    use_tension: bool = True,
    use_energy: bool = False,
    use_voicing: bool = False,
    hop_size: int = 512,
    sample_rate: int = 44100,
    num_mel_bins: int = 128,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "character.yaml").write_text(
        yaml.safe_dump({"name": name, "author": "BDF Studio Test"}, sort_keys=False),
        encoding="utf-8",
    )
    phonemes = {
        "SP": 0,
        "AP": 1,
        "hh": 2,
        "zh/x": 3,
        "zh/i": 4,
        "zh/ng": 5,
        "zh/n": 6,
        "zh/a": 7,
        "ja/s": 8,
        "ja/a": 9,
        "ja/k": 10,
        "ja/u": 11,
        "ja/r": 12,
        "ja/n": 13,
        "ja/N": 14,
        "ja/cl": 15,
        "ja/t": 16,
        "ja/i": 17,
        "ja/d": 18,
        "ja/ch": 19,
        "en/m": 20,
        "en/iy": 21,
        "en/f": 22,
        "en/l": 23,
        "en/ay": 24,
        "en/s": 25,
        "en/t": 26,
        "en/aa": 27,
        "en/r": 28,
        "en/z": 29,
        "yue/h": 30,
        "yue/ou": 31,
    }
    (root / "phonemes.json").write_text(json.dumps(phonemes), encoding="utf-8")
    (root / "languages.json").write_text(
        json.dumps({"zh": 1, "ja": 2, "en": 3, "yue": 4}),
        encoding="utf-8",
    )
    (root / "dsdict.yaml").write_text(
        yaml.safe_dump({
            "symbols": [
                {"symbol": "SP", "type": "vowel"},
                {"symbol": "AP", "type": "vowel"},
                {"symbol": "hh", "type": "stop"},
            ],
            "entries": [{"grapheme": "SP", "phonemes": ["SP"]}],
        }),
        encoding="utf-8",
    )
    (root / "dsdict-zh.yaml").write_text(
        yaml.safe_dump({
            "symbols": [
                {"symbol": "zh/x", "type": "stop"},
                {"symbol": "zh/i", "type": "vowel"},
                {"symbol": "zh/ng", "type": "nasal"},
                {"symbol": "zh/n", "type": "nasal"},
                {"symbol": "zh/a", "type": "vowel"},
            ],
            "entries": [
                {"grapheme": "xing", "phonemes": ["zh/x", "zh/i", "zh/ng"]},
                {"grapheme": "na", "phonemes": ["zh/n", "zh/a"]},
            ],
        }),
        encoding="utf-8",
    )
    # Include unquoted "no" deliberately to assert YAML 1.1 BaseLoader doesn't coerce it to False
    (root / "dsdict-ja.yaml").write_text(
        "symbols:\n"
        "  - {symbol: ja/s, type: stop}\n"
        "  - {symbol: ja/a, type: vowel}\n"
        "  - {symbol: ja/k, type: stop}\n"
        "  - {symbol: ja/u, type: vowel}\n"
        "  - {symbol: ja/r, type: stop}\n"
        "  - {symbol: ja/n, type: stop}\n"
        "  - {symbol: ja/N, type: stop}\n"
        "  - {symbol: ja/cl, type: stop}\n"
        "entries:\n"
        "  - grapheme: さ\n    phonemes: [ja/s, ja/a]\n"
        "  - grapheme: く\n    phonemes: [ja/k, ja/u]\n"
        "  - grapheme: ら\n    phonemes: [ja/r, ja/a]\n"
        "  - grapheme: no\n    phonemes: [ja/n, ja/a]\n"
        "  - grapheme: N\n    phonemes: [ja/N]\n"
        "  - grapheme: cl\n    phonemes: [ja/cl]\n",
        encoding="utf-8",
    )
    (root / "dsdict-en.yaml").write_text(
        yaml.safe_dump({
            "symbols": [
                {"symbol": "en/m", "type": "nasal"},
                {"symbol": "en/iy", "type": "vowel"},
                {"symbol": "en/f", "type": "stop"},
                {"symbol": "en/l", "type": "stop"},
                {"symbol": "en/ay", "type": "vowel"},
                {"symbol": "en/s", "type": "stop"},
                {"symbol": "en/t", "type": "stop"},
                {"symbol": "en/aa", "type": "vowel"},
                {"symbol": "en/r", "type": "stop"},
                {"symbol": "en/z", "type": "stop"},
            ],
            "replacements": [
                {"from": "m", "to": "en/m"},
                {"from": "iy", "to": "en/iy"},
                {"from": "f", "to": "en/f"},
                {"from": "l", "to": "en/l"},
                {"from": "ay", "to": "en/ay"},
                {"from": "s", "to": "en/s"},
                {"from": "t", "to": "en/t"},
                {"from": "aa", "to": "en/aa"},
                {"from": "r", "to": "en/r"},
                {"from": "z", "to": "en/z"},
                {"from": "hh", "to": "hh"},
            ],
        }),
        encoding="utf-8",
    )
    (root / "dsdict-yue.yaml").write_text(
        yaml.safe_dump({
            "symbols": [{"symbol": "yue/h", "type": "stop"}, {"symbol": "yue/ou", "type": "vowel"}],
            "entries": [{"grapheme": "hou2", "phonemes": ["yue/h", "yue/ou"]}, {"grapheme": "hou", "phonemes": ["yue/h", "yue/ou"]}],
        }),
        encoding="utf-8",
    )
    (root / "dsdict-unused.yaml").write_text(":::INVALID_YAML_SHOULD_NOT_LOAD_EAGERLY:::", encoding="utf-8")

    # Minimal placeholder model files (unit tests monkeypatch InferenceSession)
    for model_name in ("acoustic.onnx", "linguistic.onnx", "dur.onnx", "pitch.onnx", "variance.onnx"):
        (root / model_name).write_bytes(b"FAKE_ONNX")

    spk_paths: list[str] = []
    if speakers:
        emb_dir = root / "embeds"
        emb_dir.mkdir(exist_ok=True)
        for idx, spk in enumerate(speakers):
            vec = np.full((16,), float(idx + 1), dtype="<f4")
            p = emb_dir / f"{spk}.emb"
            vec.tofile(p)
            spk_paths.append(f"embeds/{spk}")

    ds_cfg: dict = {
        "acoustic": "acoustic.onnx",
        "linguistic": "linguistic.onnx",
        "dur": "dur.onnx",
        "pitch": "pitch.onnx",
        "variance": "variance.onnx",
        "phonemes": "phonemes.json",
        "languages": "languages.json",
        "hidden_size": 16,
        "sample_rate": sample_rate,
        "hop_size": hop_size,
        "win_size": 2048,
        "fft_size": 2048,
        "num_mel_bins": num_mel_bins,
        "mel_fmin": 40.0,
        "mel_fmax": 16000.0,
        "mel_base": mel_base,
        "mel_scale": "slaney",
        "use_continuous_acceleration": True,
        "use_variable_depth": True,
        "max_depth": 0.4,
        "use_breathiness_embed": use_breathiness,
        "use_tension_embed": use_tension,
        "use_energy_embed": use_energy,
        "use_voicing_embed": use_voicing,
        "predict_dur": True,
    }
    if spk_paths:
        ds_cfg["speakers"] = spk_paths
    if include_vocoder:
        voc_dir = root / "vocoder"
        _write_fake_vocoder(voc_dir, mel_base=mel_base, hop_size=hop_size, sample_rate=sample_rate, num_mel_bins=num_mel_bins)
        ds_cfg["vocoder"] = "vocoder"

    (root / "dsconfig.yaml").write_text(yaml.safe_dump(ds_cfg, sort_keys=False), encoding="utf-8")
    return root


def _write_fake_vocoder(
    root: Path,
    *,
    name: str = "TestHifiGAN",
    mel_base: str = "10",
    hop_size: int = 512,
    sample_rate: int = 44100,
    num_mel_bins: int = 128,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "model.onnx").write_bytes(b"FAKE_VOCODER_ONNX")
    (root / "vocoder.yaml").write_text(
        yaml.safe_dump({
            "name": name,
            "model": "model.onnx",
            "sample_rate": sample_rate,
            "hop_size": hop_size,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": num_mel_bins,
            "mel_fmin": 40.0,
            "mel_fmax": 16000.0,
            "mel_base": mel_base,
            "mel_scale": "slaney",
            "pitch_controllable": True,
        }),
        encoding="utf-8",
    )
    return root


class _StubMeta:
    def __init__(self, name: str, shape: list) -> None:
        self.name = name
        self.shape = shape


class _StubSession:
    def __init__(self, kind: str, recorded_calls: list[tuple[str, dict]]) -> None:
        self.kind = kind
        self.recorded_calls = recorded_calls
        if kind == "linguistic":
            self._inputs = [
                _StubMeta("tokens", [1, "T"]),
                _StubMeta("languages", [1, "T"]),
                _StubMeta("word_div", [1, "W"]),
                _StubMeta("word_dur", [1, "W"]),
                _StubMeta("ph_dur", [1, "T"]),
            ]
            self._outputs = [_StubMeta("encoder_out", [1, "T", 16]), _StubMeta("x_masks", [1, "T"])]
        elif kind == "dur":
            self._inputs = [
                _StubMeta("encoder_out", [1, "T", 16]),
                _StubMeta("x_masks", [1, "T"]),
                _StubMeta("ph_midi", [1, "T"]),
                _StubMeta("spk_embed", [1, "T", 16]),
            ]
            self._outputs = [_StubMeta("ph_dur_pred", [1, "T"])]
        elif kind == "pitch":
            self._inputs = [
                _StubMeta("encoder_out", [1, "T", 16]),
                _StubMeta("ph_dur", [1, "T"]),
                _StubMeta("note_midi", [1, "N"]),
                _StubMeta("note_dur", [1, "N"]),
                _StubMeta("pitch", [1, "F"]),
                _StubMeta("expr", [1, "F"]),
                _StubMeta("retake", [1, "F"]),
                _StubMeta("spk_embed", [1, "F", 16]),
                _StubMeta("steps", []),  # 0-D scalar!
            ]
            self._outputs = [_StubMeta("pitch_pred", [1, "F"])]
        elif kind == "variance":
            self._inputs = [
                _StubMeta("encoder_out", [1, "T", 16]),
                _StubMeta("ph_dur", [1, "T"]),
                _StubMeta("pitch", [1, "F"]),
                _StubMeta("breathiness", [1, "F"]),
                _StubMeta("tension", [1, "F"]),
                _StubMeta("retake", [1, "F", 2]),
                _StubMeta("spk_embed", [1, "F", 16]),
                _StubMeta("steps", []),
            ]
            self._outputs = [_StubMeta("breathiness_pred", [1, "F"]), _StubMeta("tension_pred", [1, "F"])]
        elif kind == "acoustic":
            self._inputs = [
                _StubMeta("tokens", [1, "T"]),
                _StubMeta("languages", [1, "T"]),
                _StubMeta("durations", [1, "T"]),
                _StubMeta("f0", [1, "F"]),
                _StubMeta("breathiness", [1, "F"]),
                _StubMeta("tension", [1, "F"]),
                _StubMeta("spk_embed", [1, "F", 16]),
                _StubMeta("depth", []),  # 0-D scalar!
                _StubMeta("steps", [1]),  # 1-D vector!
            ]
            self._outputs = [_StubMeta("mel", [1, "F", 128])]
        else:  # vocoder
            self._inputs = [_StubMeta("mel", [1, "F", 128]), _StubMeta("f0", [1, "F"])]
            self._outputs = [_StubMeta("waveform", [1, "S"])]

    def get_inputs(self):
        return self._inputs

    def get_outputs(self):
        return self._outputs

    def run(self, _output_names, feeds):
        self.recorded_calls.append((self.kind, feeds))
        if self.kind == "linguistic":
            t_len = feeds["tokens"].shape[1]
            return [np.ones((1, t_len, 16), dtype=np.float32), np.ones((1, t_len), dtype=bool)]
        if self.kind == "dur":
            t_len = feeds["encoder_out"].shape[1]
            return [np.full((1, t_len), 10.0, dtype=np.float32)]
        if self.kind == "pitch":
            f_len = feeds["pitch"].shape[1]
            first_midi = float(feeds["note_midi"][0][0])
            return [np.full((1, f_len), first_midi + 0.25, dtype=np.float32)]
        if self.kind == "variance":
            f_len = feeds["pitch"].shape[1]
            return [np.zeros((1, f_len), dtype=np.float32), np.zeros((1, f_len), dtype=np.float32)]
        if self.kind == "acoustic":
            f_len = feeds["f0"].shape[1]
            # Encode mean tension/breathiness into mel energy so tests see variance effect
            bias = float(np.mean(feeds["breathiness"])) * 0.01 + float(np.mean(feeds["tension"])) * 0.05
            return [np.full((1, f_len, 128), 1.0 + bias, dtype=np.float32)]
        # vocoder -> sine wave driven by input f0 and mel mean
        f0 = feeds["f0"].reshape(-1)
        mel_gain = 0.25 + min(0.25, abs(float(np.mean(feeds["mel"]))) * 0.05)
        hop = 512
        phases = np.cumsum(np.repeat(f0, hop) / 44100.0)
        wav = (mel_gain * np.sin(2.0 * np.pi * phases)).astype(np.float32)
        return [wav.reshape(1, -1)]


def test_japanese_pure_python_g2p():
    assert japanese_moras("さくらのはな") == ["sa", "ku", "ra", "no", "ha", "na"]
    assert japanese_moras("キャットー") == ["kya", "cl", "to", "o"]
    assert japanese_moras("しんぱい") == ["shi", "n", "pa", "i"]
    # Check ti/tu/di/du clean separation rather than collapsing blindly
    assert japanese_moras("てぃ でぃ とぅ どぅ") == ["ti", "di", "tu", "du"]
    assert japanese_moras("kya tsu") == ["kya", "tsu"]
    tokens = japanese_tokens("さくら")
    assert [t.symbol for t in tokens] == ["s", "a", "k", "ɯ", "ɾ", "a"]


def test_diffsinger_phonemes_lazy_baseloader_and_multilingual_resolution(tmp_path):
    _write_fake_diffsinger_voicebank(tmp_path / "vb_root", include_vocoder=False)
    lib = DiffSingerLibrary(data_dir=tmp_path / "data", voicebanks_dir=tmp_path)
    vb = lib.get_voicebank("vb_root")

    # dsdict-unused.yaml contains malformed YAML; lazy loading succeeds without parsing unused dicts
    res = load_voicebank_phoneme_resources(vb)
    assert "unused" not in res._loaded_langs

    # Cache hit returns same object for identical mtime
    assert load_voicebank_phoneme_resources(vb) is res

    # Verify BaseLoader kept unquoted "no" as literal string "no", NOT False
    ja_no, rest_no = resolve_note_diffsinger_phonemes(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="no"), "ja", res)
    assert not rest_no
    assert ja_no == ["ja/n", "ja/a"]

    # English uses cmudict ARPAbet first (so "me" -> ["en/m", "en/iy"], NOT IPA "i")
    en_me, _ = resolve_note_diffsinger_phonemes(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="me"), "en", res)
    assert en_me == ["en/m", "en/iy"]

    # Mandarin + Cantonese + manual phoneme override + mixed + REST
    zh_p, _ = resolve_note_diffsinger_phonemes(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="星"), "zh", res)
    assert zh_p == ["zh/x", "zh/i", "zh/ng"]
    yue_p, _ = resolve_note_diffsinger_phonemes(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="好"), "yue", res)
    assert yue_p == ["yue/h", "yue/ou"]
    mixed_p, _ = resolve_note_diffsinger_phonemes(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="星me"), "mixed", res)
    assert mixed_p == ["zh/x", "zh/i", "zh/ng", "en/m", "en/iy"]
    sp_p, is_rest = resolve_note_diffsinger_phonemes(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="SP"), "zh", res)
    assert is_rest and sp_p == ["SP"]
    manual_p, _ = resolve_note_diffsinger_phonemes(
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="任意", phonemes=[Phoneme(symbol="n", start_ms=0, duration_ms=50, is_vowel=False), Phoneme(symbol="a", start_ms=50, duration_ms=100, is_vowel=True)]),
        "zh",
        res,
    )
    assert manual_p == ["zh/n", "zh/a"]


def test_diffsinger_library_security_compatibility_and_lifecycle(tmp_path):
    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    vb_src = _write_fake_diffsinger_voicebank(tmp_path / "pkg" / "MyVB", include_vocoder=False, mel_base="10", hop_size=512)
    voc_ok_src = _write_fake_vocoder(tmp_path / "pkg" / "VocOK", name="VocOK", mel_base="e", hop_size=512)
    voc_bad_src = _write_fake_vocoder(tmp_path / "pkg" / "VocBad", name="VocBad", mel_base="10", hop_size=256)

    # Zip voicebank into .ouvb & zip vocoder into .oudep
    vb_ouvb = tmp_path / "MyVB.ouvb"
    with zipfile.ZipFile(vb_ouvb, "w") as zf:
        for f in vb_src.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(vb_src.parent))
    voc_oudep = tmp_path / "VocOK.oudep"
    with zipfile.ZipFile(voc_oudep, "w") as zf:
        for f in voc_ok_src.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(voc_ok_src))

    imp_vb = lib.import_path(vb_ouvb)
    assert imp_vb["kind"] == "voicebank" and len(imp_vb["voicebanks"]) == 1
    imp_voc = lib.import_path(voc_oudep)
    assert imp_voc["kind"] == "vocoder" and len(imp_voc["vocoders"]) == 1
    lib.import_path(voc_bad_src, kind_hint="vocoder")

    vb = lib.select_voicebank()
    voc_ok = lib.get_vocoder(imp_voc["vocoders"][0]["id"])
    voc_bad = next(v for v in lib.list_vocoders() if v.name == "VocBad")

    # mel_base difference ("10" vs "e") is compatible (converted dynamically); hop_size difference is rejected
    ok, reasons = is_vocoder_compatible(vb, voc_ok)
    assert ok and reasons == []
    ok_bad, bad_reasons = is_vocoder_compatible(vb, voc_bad)
    assert not ok_bad and any("hop_size" in r for r in bad_reasons)
    with pytest.raises(ValueError, match="incompatible"):
        lib.resolve_vocoder_for_voicebank(vb, voc_bad.id)

    # Reject ZIP-slip path traversal
    evil_zip = tmp_path / "evil_slip.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "pwned")
    with pytest.raises(ValueError, match="traversal|unsafe|zip-slip"):
        lib.import_path(evil_zip)

    # Reject symlink archive member
    sym_zip = tmp_path / "evil_symlink.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zi = zipfile.ZipInfo("evil_link")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, "/etc/passwd")
    with pytest.raises(ValueError, match="symlink"):
        lib.import_path(sym_zip)

    # Safe deletion
    assert lib.delete_voicebank(vb.id) is True
    assert lib.list_voicebanks() == []
    assert lib.delete_vocoder(voc_ok.id) is True


def test_diffsinger_engine_warm_cache_vram_scalar_packing_melbase_and_variance(tmp_path, monkeypatch):
    vram = VRAMManager()
    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    vb_src = _write_fake_diffsinger_voicebank(
        tmp_path / "src_vb",
        speakers=["spk_a", "spk_b"],
        mel_base="10",
        use_breathiness=True,
        use_tension=True,
        use_energy=False,
        use_voicing=False,
    )
    # Give standalone vocoder mel_base="e" to exercise log10 -> ln conversion
    _write_fake_vocoder(vb_src / "vocoder", mel_base="e")
    lib.import_path(vb_src)

    recorded_calls: list[tuple[str, dict]] = []

    def fake_session_factory(path, sess_options=None, providers=None):
        name = Path(path).name
        if "linguistic" in name:
            return _StubSession("linguistic", recorded_calls)
        if "dur" in name:
            return _StubSession("dur", recorded_calls)
        if "pitch" in name:
            return _StubSession("pitch", recorded_calls)
        if "variance" in name:
            return _StubSession("variance", recorded_calls)
        if "acoustic" in name:
            return _StubSession("acoustic", recorded_calls)
        return _StubSession("vocoder", recorded_calls)

    monkeypatch.setattr("onnxruntime.InferenceSession", fake_session_factory)
    engine = DiffSingerEngine(library=lib, vram=vram, force_cpu=True)

    proj = Project(bpm=120)
    track = Track(
        name="DS Track",
        type=TrackType.VOCAL,
        language="ja",
        vocal_engine="diffsinger",
        diffsinger_steps=16,
        diffsinger_depth=0.9,  # > max_depth=0.4 -> must clamp cleanly to 0.4
    )
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="さ"))
    track.add_note(Note(start_ticks=480, duration_ticks=480, pitch=67, lyric="く"))
    track.add_note(Note(start_ticks=960, duration_ticks=480, pitch=69, lyric="-"))
    track.automation.air = [EnvelopePoint(ticks=0, value=0.9)]
    track.automation.tension = [EnvelopePoint(ticks=0, value=0.8)]
    proj.add_track(track)

    out_wav = tmp_path / "out.wav"
    res = engine.synthesize(proj, track, out_wav, target_sample_rate=44100)
    assert out_wav.is_file()
    info = sf.info(str(out_wav))
    assert info.samplerate == 44100 and info.frames > 0
    assert res.expression_mode == "hybrid_neural_dsp"
    assert res.neural_channels == ["air", "tension"]

    # Check 0-D scalar depth & 1-D vector steps packing, plus clamped depth <= max_depth (0.4),
    # and log10 -> ln mel conversion (~ln(10) = 2.302585 factor into vocoder!)
    acoustic_feeds = next(f for k, f in recorded_calls if k == "acoustic")
    assert acoustic_feeds["depth"].ndim == 0
    assert float(acoustic_feeds["depth"]) == pytest.approx(0.4, abs=1e-4)
    assert acoustic_feeds["steps"].ndim == 1 and int(acoustic_feeds["steps"][0]) == 16

    vocoder_feeds = next(f for k, f in recorded_calls if k == "vocoder")
    assert float(np.mean(vocoder_feeds["mel"])) > 2.0  # converted by * ln(10)

    # Second call reuses warm ORT sessions
    hits_before = engine.status()["session_hits"]
    pred = engine.predict_pitch_and_duration(proj, track)
    assert len(pred["times"]) > 0 and len(pred["phoneme_timings"]) > 0
    assert engine.status()["session_hits"] > hits_before

    # VRAMManager evicts DiffSinger sessions when switching engines
    evicted = vram.evict_other_engines(keep_family="acestep")
    assert "diffsinger" in evicted
    assert engine.status()["loaded_count"] == 0


@pytest.mark.asyncio
async def test_render_service_diffsinger_selective_dsp_bypass_and_predicted_f0(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    proj = store.create("Selective Bypass")
    track = proj.add_track(Track(name="Lead", language="ja", vocal_engine="diffsinger"))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="さ"))
    track.automation.air = [EnvelopePoint(ticks=0, value=0.95)]
    track.automation.energy = [EnvelopePoint(ticks=0, value=0.85)]
    store.save(proj)

    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    vb_src = _write_fake_diffsinger_voicebank(tmp_path / "vb_src", mel_base="e", use_breathiness=True, use_tension=True)
    lib.import_path(vb_src)
    svc = RenderService(store, tmp_path / "renders")
    svc.diffsinger_library = lib
    svc.diffsinger_engine = DiffSingerEngine(lib, force_cpu=True)

    recorded_calls: list[tuple[str, dict]] = []
    monkeypatch.setattr("onnxruntime.InferenceSession", lambda p, **kw: _StubSession(
        "linguistic" if "linguistic" in Path(p).name else
        "dur" if "dur" in Path(p).name else
        "pitch" if "pitch" in Path(p).name else
        "variance" if "variance" in Path(p).name else
        "acoustic" if "acoustic" in Path(p).name else "vocoder",
        recorded_calls,
    ))

    dsp_called: list[str] = []
    monkeypatch.setattr("bdf_studio.server.render_service.apply_air_envelope", lambda a, sr, p, t: (dsp_called.append("air") or (a, True)))
    monkeypatch.setattr("bdf_studio.server.render_service.apply_tension_envelope", lambda a, sr, p, t: (dsp_called.append("tension") or (a, True)))
    monkeypatch.setattr("bdf_studio.server.render_service.apply_energy_envelope", lambda a, sr, p, t: (dsp_called.append("energy") or (a, True)))

    job = svc.create_job(proj.id, RenderMode.SVS_SCORE, track.id)
    done = await svc.run_vocal_render(job.id)
    assert done.status == RenderJobStatus.COMPLETED
    assert done.expression_mode == "hybrid_neural_dsp"
    assert done.predicted_f0_path and Path(done.predicted_f0_path).is_file()
    # Air and Tension were handled neurally -> bypassed in DSP; Energy was NOT in acoustic.onnx -> kept in DSP!
    assert "air" not in dsp_called
    assert "tension" not in dsp_called
    assert "energy" in dsp_called


def test_render_fingerprint_legacy_preservation_and_diffsinger_parity():
    proj = Project(bpm=120)
    track = Track(name="Lead", language="zh")
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    proj.add_track(track)

    legacy_hash = vocal_render_input_hash(proj, track)
    # Explicit defaults preserve legacy hash byte-for-byte
    explicit_defaults = track.model_copy(deep=True)
    explicit_defaults.vocal_engine = "auto"
    explicit_defaults.diffsinger_steps = 20
    explicit_defaults.diffsinger_depth = 1.0
    assert vocal_render_input_hash(proj, explicit_defaults) == legacy_hash

    ds_track = track.model_copy(deep=True)
    ds_track.vocal_engine = "diffsinger"
    ds_track.diffsinger_voicebank_id = "chiaki"
    ds_track.diffsinger_steps = 30
    ds_track.diffsinger_depth = 0.3
    ds_track.diffsinger_speaker_mix = {"b": 0.3, "a": 0.7}
    ds_track.diffsinger_language = "ja"
    ds_hash = vocal_render_input_hash(proj, ds_track)
    assert ds_hash != legacy_hash

    # Cross-check exact TypeScript parity using node + tsc on frontend/src/renderFingerprint.ts
    frontend_dir = Path(__file__).resolve().parents[1] / "frontend"
    tsc_bin = frontend_dir / "node_modules" / "typescript" / "bin" / "tsc"
    if tsc_bin.exists():
        py_payload = json.dumps({"project": proj.model_dump(mode="json"), "legacy_track": track.model_dump(mode="json"), "ds_track": ds_track.model_dump(mode="json")})
        node_script = (
            "const fs=require('fs'), os=require('os'), path=require('path'), {execFileSync}=require('child_process');"
            "const out=fs.mkdtempSync(path.join(os.tmpdir(),'ds-fp-'));"
            "try{execFileSync(process.execPath,['node_modules/typescript/bin/tsc','src/renderFingerprint.ts','--outDir',out,'--module','commonjs','--target','es2020','--skipLibCheck','--ignoreConfig'],{stdio:'pipe'});"
            "const {vocalRenderInputHash}=require(path.join(out,'renderFingerprint.js'));"
            f"const d={py_payload};"
            "console.log(JSON.stringify({legacy:vocalRenderInputHash({...d.project,tracks:[d.legacy_track]},d.legacy_track),ds:vocalRenderInputHash({...d.project,tracks:[d.ds_track]},d.ds_track)}));"
            "}finally{fs.rmSync(out,{recursive:true,force:true});}"
        )
        proc = subprocess.run(["node", "-e", node_script], cwd=frontend_dir, capture_output=True, text=True, check=True)
        ts_hashes = json.loads(proc.stdout.strip())
        assert ts_hashes["legacy"] == legacy_hash
        assert ts_hashes["ds"] == ds_hash


def test_diffsinger_rest_cli_diagnostics_and_mcp_integration(tmp_path, monkeypatch):
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    proj = store.create("DiffSinger Integration")
    tr = proj.add_track(Track(name="JP Lead", language="ja"))
    tr.add_note(Note(start_ticks=0, duration_ticks=480, pitch=64, lyric="さ"))
    store.save(proj)

    monkeypatch.setattr(app_module, "DATA", data)
    monkeypatch.setattr(app_module, "store", store)
    rs = RenderService(store, data / "renders")
    monkeypatch.setattr(app_module, "render_service", rs)

    vb_src = _write_fake_diffsinger_voicebank(tmp_path / "ChiakiSrc", mel_base="e")
    recorded_calls: list[tuple[str, dict]] = []
    monkeypatch.setattr("onnxruntime.InferenceSession", lambda p, **kw: _StubSession(
        "linguistic" if "linguistic" in Path(p).name else
        "dur" if "dur" in Path(p).name else
        "pitch" if "pitch" in Path(p).name else
        "variance" if "variance" in Path(p).name else
        "acoustic" if "acoustic" in Path(p).name else "vocoder",
        recorded_calls,
    ))

    client = TestClient(app_module.app)

    # StrictRequestModel rejects extra keys with 422
    assert client.post("/api/diffsinger/import", json={"path": str(vb_src), "extraKey": 1}).status_code == 422
    assert client.post(f"/api/projects/{proj.id}/tracks/{tr.id}/predict-pitch", json={"steps": 12, "bogus": 1}).status_code == 422
    assert client.post(f"/api/projects/{proj.id}/tracks", json={"name": "Bad", "unknown": 1}).status_code == 422

    # Archive upload via multipart endpoint
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        for f in vb_src.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(vb_src.parent))
    res_up = client.post("/api/diffsinger/import-archive", files={"file": ("ChiakiSrc.zip", zip_buf.getvalue(), "application/zip")}, data={"kind": "voicebank"})
    assert res_up.status_code == 200, res_up.text
    assert len(res_up.json()["voicebanks"]) == 1

    vbs = client.get("/api/diffsinger/voicebanks").json()
    assert len(vbs) == 1
    assert len(client.get("/api/diffsinger/vocoders").json()) == 1
    assert "loaded_count" in client.get("/api/diffsinger/status").json()

    # Predict AI pitch REST endpoint -> GET predicted-f0
    pred = client.post(f"/api/projects/{proj.id}/tracks/{tr.id}/predict-pitch", json={"voicebank_id": vbs[0]["id"], "steps": 8})
    assert pred.status_code == 200, pred.text
    assert len(pred.json()["times"]) > 0
    fetched = client.get(f"/api/projects/{proj.id}/tracks/{tr.id}/predicted-f0")
    assert fetched.status_code == 200 and len(fetched.json()["times"]) == len(pred.json()["times"])

    # Runtime diagnostics includes diffsinger readiness cleanly
    diag = collect_runtime_diagnostics(data_dir=data)
    assert diag["diffsinger"]["ready"] is True
    assert diag["diffsinger"]["voicebanks_count"] == 1

    # Create track with DiffSinger fields
    created = client.post(f"/api/projects/{proj.id}/tracks", json={"name": "DS2", "language": "ja", "vocal_engine": "diffsinger", "diffsinger_steps": 18, "diffsinger_depth": 0.4})
    assert created.status_code == 200, created.text
    assert created.json()["vocal_engine"] == "diffsinger"

    # CLI commands & MCP tools sanity
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(data))
    monkeypatch.setattr(mcp_module, "store", store)
    monkeypatch.setattr(mcp_module, "render_service", rs)
    mcp_list = json.loads(mcp_module.list_diffsinger_voicebanks())
    assert len(mcp_list["voicebanks"]) == 1
    mcp_updated = json.loads(mcp_module.set_track_vocal_engine(proj.id, tr.id, vocal_engine="diffsinger", diffsinger_voicebank_id=vbs[0]["id"], diffsinger_steps=16, diffsinger_depth=0.35))
    assert mcp_updated["vocal_engine"] == "diffsinger" and mcp_updated["diffsinger_steps"] == 16

    # Clean delete REST endpoint
    del_res = client.delete(f"/api/diffsinger/voicebanks/{vbs[0]['id']}")
    assert del_res.status_code == 200 and del_res.json()["ok"] is True

    # CLI main invocation for diffsinger list
    cli_out = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "diffsinger", "list"],
        env={**dict(**app_module.os.environ), "BDF_STUDIO_DATA_DIR": str(data)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "voicebanks" in json.loads(cli_out.stdout)


def test_diffsinger_archive_import_preserves_filename_and_generic_fallback(tmp_path):
    import io
    import zipfile

    from bdf_studio.core.diffsinger_library import DiffSingerLibrary

    lib = DiffSingerLibrary(data_dir=tmp_path / "data")

    def make_zip(char_name: str, nested_folder: str | None = None) -> bytes:
        buf = io.BytesIO()
        prefix = f"{nested_folder}/" if nested_folder else ""
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(f"{prefix}character.txt", f"name={char_name}\n")
            zf.writestr(
                f"{prefix}dsconfig.yaml",
                "acoustic: acoustic.onnx\nphonemes: phonemes.txt\nsample_rate: 44100\nhop_size: 512\nnum_mel_bins: 128\n",
            )
            zf.writestr(f"{prefix}phonemes.txt", "a\nSP\nAP\n")
            zf.writestr(f"{prefix}acoustic.onnx", "stub")
        return buf.getvalue()

    res_named = lib.import_archive_bytes("MySinger_v2.zip", make_zip("Sakura"))
    assert Path(res_named["install_dir"]).name == "MySinger_v2"

    # Generic upload/package names must fall back to character.txt or inner folder, never 'upload'
    res_generic = lib.import_archive_bytes("package.zip", make_zip("CHiAKi_Lite", nested_folder="inner"))
    assert Path(res_generic["install_dir"]).name == "CHiAKi_Lite"
    assert "upload" not in Path(res_generic["install_dir"]).name.lower()


def test_diffsinger_detects_silent_cuda_cpu_fallback_and_cached_status_probe(tmp_path, monkeypatch):
    from pathlib import Path as _Path

    import bdf_studio.engines.diffsinger as ds_mod
    from bdf_studio.core.diffsinger_library import DiffSingerLibrary
    from bdf_studio.engines.diffsinger import DiffSingerEngine

    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    engine = DiffSingerEngine(lib)
    monkeypatch.setattr(ds_mod.ort, "get_available_providers", lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"])

    class SilentFallbackSession:
        def get_providers(self):
            return ["CPUExecutionProvider"]

    probe_calls = []

    def fake_inference_session(model_or_bytes, **kwargs):
        probe_calls.append(type(model_or_bytes))
        return SilentFallbackSession()

    monkeypatch.setattr(ds_mod.ort, "InferenceSession", fake_inference_session)
    st1 = engine.status()
    st2 = engine.status()
    assert len(probe_calls) == 1  # cached until unload()
    assert st1["gpu_accelerated"] is False
    assert st1["active_provider"] == "CPUExecutionProvider"
    assert "CUDAExecutionProvider unavailable at runtime" in st1["last_fallback_reason"]
    assert st2["providers"] == ["CPUExecutionProvider"]

    # After unload(), probe state resets and _get_session also detects silent fallback cleanly.
    engine.unload()
    onnx_file = tmp_path / "dummy.onnx"
    onnx_file.write_bytes(b"stub")
    sess = engine._get_session(_Path(onnx_file))
    assert isinstance(sess, SilentFallbackSession)
    st3 = engine.status()
    assert st3["gpu_accelerated"] is False
    assert "CUDAExecutionProvider unavailable at runtime" in st3["last_fallback_reason"]


def test_diffsinger_rejects_silent_waveform_on_voiced_phrases_and_allows_pure_rest_or_empty_phrases(
    tmp_path,
    monkeypatch,
):
    from bdf_studio.engines.base import EngineUnavailable

    vram = VRAMManager()
    lib = DiffSingerLibrary(data_dir=tmp_path / "data")
    vb_src = _write_fake_diffsinger_voicebank(tmp_path / "src_vb")
    lib.import_path(vb_src)

    vocoder_peak = {"amp": 0.0}

    class _SilentVocoderStubSession(_StubSession):
        def run(self, _output_names, feeds):
            if self.kind == "vocoder":
                f0 = feeds["f0"].reshape(-1)
                wav = np.full((1, len(f0) * 512), float(vocoder_peak["amp"]), dtype=np.float32)
                return [wav]
            return super().run(_output_names, feeds)

    recorded_calls: list[tuple[str, dict]] = []

    def fake_session_factory(path, sess_options=None, providers=None):
        name = Path(path).name
        for kind in ("linguistic", "dur", "pitch", "variance", "acoustic"):
            if kind in name:
                return _SilentVocoderStubSession(kind, recorded_calls)
        return _SilentVocoderStubSession("vocoder", recorded_calls)

    monkeypatch.setattr("onnxruntime.InferenceSession", fake_session_factory)
    engine = DiffSingerEngine(library=lib, vram=vram, force_cpu=True)

    proj = Project(bpm=120)
    voiced_track = Track(
        name="Voiced DS",
        type=TrackType.VOCAL,
        language="zh",
        vocal_engine="diffsinger",
        notes=[Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="星")],
    )

    # 1. All-zero waveform on a voiced phrase must raise EngineUnavailable and write no WAV.
    zero_out = tmp_path / "silent_zero.wav"
    with pytest.raises(EngineUnavailable, match="DiffSinger produced silent output"):
        engine.synthesize(proj, voiced_track, zero_out)
    assert not zero_out.exists()
    assert engine.status()["renders_completed"] == 0

    # 2. Near-zero silence at the 1e-5 boundary must also be rejected without writing WAV.
    engine._phrase_cache.clear()
    vocoder_peak["amp"] = 1e-5
    near_zero_out = tmp_path / "silent_1e5.wav"
    with pytest.raises(EngineUnavailable, match="DiffSinger produced silent output"):
        engine.synthesize(proj, voiced_track, near_zero_out)
    assert not near_zero_out.exists()
    assert engine.status()["renders_completed"] == 0

    # 3. Pure rest-only track (no voiced notes) keeps legacy silent WAV behavior without false positive.
    engine._phrase_cache.clear()
    vocoder_peak["amp"] = 0.0
    rest_track = Track(
        name="Rest Only DS",
        type=TrackType.VOCAL,
        language="zh",
        vocal_engine="diffsinger",
        notes=[Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="SP")],
    )
    rest_out = tmp_path / "pure_rest.wav"
    engine.synthesize(proj, rest_track, rest_out)
    assert rest_out.is_file()

    # 4. Empty phrases list (len(phrases) == 0) keeps legacy behavior without false positive.
    monkeypatch.setattr(engine, "_split_notes_into_phrases", lambda _p, _n: [])
    empty_phrases_out = tmp_path / "empty_phrases.wav"
    engine.synthesize(proj, voiced_track, empty_phrases_out)
    assert empty_phrases_out.is_file()

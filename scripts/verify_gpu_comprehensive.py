#!/usr/bin/env python3
"""Comprehensive real-GPU acceptance matrix for OpenACE on CUDA hardware.

This script never uses OPENACE_CI_SYNTH_FIXTURE. It renders short real SVS/SVC and
ACE-Step outputs, measures objective audio/F0/ASR gates, exercises the production
HTTP render queue and exports, and writes machine-readable results under
artifacts/gpu_comprehensive/.
"""
from __future__ import annotations

# ruff: noqa: E402
import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bdf_studio.core.audio import (
    integrated_loudness_lufs,
    read_audio,
    resample_linear,
    true_peak_db,
)
from bdf_studio.core.diagnostics import (
    extract_f0,
    rendered_vocal_acoustic_metrics,
    write_acoustic_metrics,
    write_diagnostic,
)
from bdf_studio.core.models import EnvelopePoint, Note, Project, Track, Vibrato
from bdf_studio.core.platform_utils import is_windows, utf8_subprocess_env
from bdf_studio.core.unison import add_unison_voice, configure_unison
from bdf_studio.engines.acestep import ACEStepEngine
from bdf_studio.engines.separation import DemucsStemSeparator
from bdf_studio.engines.soulx import SoulXSingerEngine
from bdf_studio.engines.speech import PiperSpeechEngine
from bdf_studio.importers.audio import transcribe_lyric_words

OUT = ROOT / "artifacts" / "gpu_comprehensive"
EXAMPLE = ROOT / "external/SoulX-Singer/example/audio"
PPQ = 480
BPM = 120.0
QUARTER = 480


def note(index: int, lyric: str, pitch: int, duration: int = QUARTER, start: int | None = None, **kwargs) -> Note:
    return Note(start_ticks=index * QUARTER if start is None else start, duration_ticks=duration, pitch=pitch, lyric=lyric, **kwargs)


def make_project(name: str, language: str, lyrics: list[str], *, envelope: bool = False, vibrato: bool = False, unison: bool = False, gap: bool = False) -> tuple[Project, Track]:
    pitches = [60, 62, 64, 65, 67, 65, 62, 60][: len(lyrics)]
    notes = []
    for index, (lyric, pitch) in enumerate(zip(lyrics, pitches, strict=True)):
        start = index * QUARTER + (QUARTER * 6 if gap and index >= 4 else 0)
        kwargs = {}
        if vibrato and index >= 2:
            kwargs["vibrato"] = Vibrato(start_ratio=0.25, depth_cents=55.0, frequency_hz=5.2, attack_ratio=0.2, release_ratio=0.2)
        notes.append(note(index, lyric, pitch, start=start, **kwargs))
    project = Project(title=f"gpu-{name}", bpm=BPM)
    track = Track(name=name, language=language, notes=notes)
    project.tracks.append(track)
    if envelope:
        last = max(n.end_ticks for n in notes)
        track.automation.pitch_cents = [
            EnvelopePoint(ticks=0, value=0.0),
            EnvelopePoint(ticks=max(1, last // 2), value=120.0),
            EnvelopePoint(ticks=last, value=-40.0),
        ]
    if unison:
        ref = str(reference_for(language))
        track.voice_id = "zero-shot-reference-1"
        track.reference_voice_path = ref
        configure_unison(project, track.id, enabled=True, offset_ms=18.0, spread=0.65)
        add_unison_voice(project, track.id, "zero-shot-reference-2", ref, gain=0.8)
    return project, track


def reference_for(language: str) -> Path:
    if language == "en" or language == "mixed":
        return EXAMPLE / "en_prompt.mp3"
    return EXAMPLE / "zh_prompt.mp3"


def mono_audio(path: Path) -> tuple[np.ndarray, int]:
    audio, sr = read_audio(path)
    mono = np.asarray(audio, dtype=np.float32)
    if mono.ndim > 1:
        mono = mono.mean(axis=1)
    return mono, sr


def audio_metrics(path: Path, expected_duration: float | None = None, duration_tolerance: float = 1.0, active_regions: list[tuple[float, float]] | None = None) -> dict:
    multichannel, sr = read_audio(path)
    samples = np.asarray(multichannel, dtype=np.float32)
    mono = samples.mean(axis=1) if samples.ndim > 1 else samples
    loudness_input = samples if samples.ndim > 1 and samples.shape[1] > 1 else mono
    duration = len(samples) / float(sr) if sr else 0.0
    finite = bool(np.isfinite(samples).all()) if samples.size else False
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    lufs = float(integrated_loudness_lufs(loudness_input, sr)) if samples.size else -120.0
    tp = float(true_peak_db(loudness_input, sr)) if samples.size else -120.0
    clipped = float(np.mean(np.abs(samples) >= 0.999)) if samples.size else 1.0
    if samples.size:
        channels = samples if samples.ndim > 1 else samples[:, None]
        channel_means = np.mean(channels, axis=0)
        max_abs_dc_offset = float(np.max(np.abs(channel_means)))
        total_power = float(np.mean(np.square(channels)))
        dc_energy_ratio = float(np.mean(np.square(channel_means)) / total_power) if total_power > 1e-12 else 1.0
        centered = channels - channel_means[None, :]
        ac_rms = float(np.sqrt(np.mean(np.square(centered))))
        spectrum_power = np.abs(np.fft.rfft(channels, axis=0)) ** 2
        frequencies = np.fft.rfftfreq(len(channels), d=1.0 / float(sr))
        sub20_power = float(np.sum(spectrum_power[frequencies <= 20.0]))
        total_fft_power = float(np.sum(spectrum_power))
        sub20hz_energy_ratio = sub20_power / total_fft_power if total_fft_power > 1e-12 else 1.0
    else:
        max_abs_dc_offset = 1.0
        dc_energy_ratio = 1.0
        sub20hz_energy_ratio = 1.0
        ac_rms = 0.0
    longest_dead = 0.0
    if samples.size:
        frame = max(1, int(sr * 0.05))
        count = int(math.ceil(len(samples) / frame))
        rms = np.array([float(np.sqrt(np.mean(np.square(mono[i * frame:(i + 1) * frame])))) for i in range(count)])
        threshold = max(1e-5, peak * 0.015)
        active = np.flatnonzero(rms >= threshold)
        if active_regions is not None:
            for start_s, end_s in active_regions:
                start_frame = max(0, int(math.floor(start_s * sr / frame)))
                end_frame = min(len(rms), int(math.ceil(end_s * sr / frame)))
                dead = 0
                for index in range(start_frame, end_frame):
                    if rms[index] < threshold:
                        dead += 1
                        longest_dead = max(longest_dead, dead * frame / float(sr))
                    else:
                        dead = 0
        elif len(active):
            dead = 0
            for index in range(active[0], active[-1] + 1):
                if rms[index] < threshold:
                    dead += 1
                    longest_dead = max(longest_dead, dead * frame / float(sr))
                else:
                    dead = 0
    result = {
        "path": str(path),
        "duration_s": round(duration, 3),
        "finite": finite,
        "peak": round(peak, 5),
        "integrated_lufs": round(lufs, 2),
        "true_peak_dbtp": round(tp, 2),
        "clipped_ratio": clipped,
        "max_abs_dc_offset": round(max_abs_dc_offset, 6),
        "dc_energy_ratio": round(dc_energy_ratio, 6),
        "sub20hz_energy_ratio": round(sub20hz_energy_ratio, 6),
        "ac_rms": round(ac_rms, 6),
        "longest_internal_dead_silence_s": round(longest_dead, 3),
    }
    failures = []
    if not finite:
        failures.append("NaN/Inf")
    if peak < 0.02:
        failures.append("peak<0.02")
    if lufs <= -40.0:
        failures.append("integrated_lufs<=-40")
    if tp > -0.3:
        failures.append("true_peak>-0.3dBTP")
    if clipped >= 0.001:
        failures.append("clipped_ratio>=0.001")
    if max_abs_dc_offset > 0.05:
        failures.append("max_abs_dc_offset>0.05")
    if dc_energy_ratio > 0.05:
        failures.append("dc_energy_ratio>0.05")
    if sub20hz_energy_ratio > 0.15:
        failures.append("sub20hz_energy_ratio>0.15")
    if ac_rms < 0.01:
        failures.append("ac_rms<0.01")
    if longest_dead > 1.5:
        failures.append("internal dead silence>1.5s")
    if expected_duration is not None and abs(duration - expected_duration) > duration_tolerance:
        failures.append(f"duration error>{duration_tolerance}s")
    result["failures"] = failures
    result["ok"] = not failures
    return result


def expected_note_seconds(project: Project, track: Track) -> float:
    return project.ticks_to_seconds(max(note.end_ticks for note in track.notes))


def correlation(a_path: Path, b_path: Path, start_s: float = 0.0, end_s: float | None = None) -> float | None:
    a, sr_a = mono_audio(a_path)
    b, sr_b = mono_audio(b_path)
    if sr_a != sr_b:
        return None
    start = int(start_s * sr_a)
    end = int((end_s if end_s is not None else min(len(a), len(b)) / sr_a) * sr_a)
    a = a[start:end]
    b = b[start:end]
    n = min(len(a), len(b))
    if n < 32:
        return None
    a = a[:n] - float(np.mean(a[:n]))
    b = b[:n] - float(np.mean(b[:n]))
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return None if denom <= 1e-12 else round(float(np.dot(a, b) / denom), 4)


def median_f0(path: Path) -> float | None:
    _times, f0 = extract_f0(path)
    finite = f0[np.isfinite(f0)]
    if not len(finite):
        return None
    return float(np.median(finite))


def pitch_shift_cents(reference: Path, shifted: Path) -> float | None:
    a = median_f0(reference)
    b = median_f0(shifted)
    if not a or not b:
        return None
    return round(float(1200.0 * math.log2(b / a)), 1)


def asr_score(path: Path, expected_tokens: list[str], language: str) -> dict:
    try:
        words, detected = transcribe_lyric_words(path, language)
        transcript = " ".join(str(word.get("text", word.get("word", ""))) for word in words).lower()
        compact = transcript.replace(" ", "")
        hits = sum(1 for token in expected_tokens if token.lower() in compact or token.lower() in transcript)
        return {"ok": hits / len(expected_tokens) >= 0.5, "score": round(hits / len(expected_tokens), 3), "hits": hits, "total": len(expected_tokens), "transcript": transcript, "detected_language": detected}
    except Exception as exc:
        return {"ok": False, "error": repr(exc)}


class Runner:
    def __init__(self, output: Path):
        self.output = output
        self.results: dict[str, dict] = {}
        self.output.mkdir(parents=True, exist_ok=True)

    def stage(self, name: str, func, *args, **kwargs):
        started = time.time()
        try:
            value = func(*args, **kwargs)
            value = value if isinstance(value, dict) else {"value": value}
            value.update({"ok": bool(value.get("ok", True)), "seconds": round(time.time() - started, 2)})
        except Exception as exc:
            value = {"ok": False, "seconds": round(time.time() - started, 2), "error": f"{type(exc).__name__}: {exc}", "traceback_tail": traceback.format_exc()[-3000:]}
        self.results[name] = value
        (self.output / "report.json").write_text(json.dumps(self.results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"stage": name, "ok": value["ok"], "seconds": value["seconds"], "error": value.get("error")}, ensure_ascii=False), flush=True)
        return value


def render_svs_case(name: str, language: str, lyrics: list[str], reference: Path, *, envelope: bool = False, vibrato: bool = False, unison: bool = False, gap: bool = False, asr_language: str | None = None) -> dict:
    project, track = make_project(name, language, lyrics, envelope=envelope, vibrato=vibrato, unison=unison, gap=gap)
    output = OUT / "svs" / f"{name}.wav"
    SoulXSingerEngine(device="cuda").render_score(project, track, output, reference_voice=reference)
    expected = expected_note_seconds(project, track)
    active_regions = None
    if gap:
        active_regions = [(project.ticks_to_seconds(item.start_ticks), project.ticks_to_seconds(item.end_ticks)) for item in track.notes]
    metrics = audio_metrics(output, expected, duration_tolerance=1.25, active_regions=active_regions)
    times, f0 = extract_f0(output)
    acoustic = rendered_vocal_acoustic_metrics(project, track.notes, times, f0, pitch_automation=track.active_vocal_automation().pitch_cents)
    write_acoustic_metrics(OUT / "svs" / f"{name}.metrics.json", acoustic)
    rendered, rendered_sr = mono_audio(output)
    write_diagnostic(OUT / "svs" / f"{name}.png", project, track.notes, rendered_audio=rendered, sample_rate=rendered_sr, actual_f0_hz=(times, f0), pitch_automation=track.active_vocal_automation().pitch_cents)
    measured = int(acoustic["onset"]["measured_count"])
    total = int(acoustic["onset"]["measured_count"] + acoustic["onset"]["unmeasured_count"])
    coverage = measured / max(1, total)
    onset_median = acoustic["onset"].get("median_abs_error_ms")
    pitch_median = acoustic["pitch"].get("median_abs_error_cents")
    failures = list(metrics["failures"])
    if coverage < 0.60:
        failures.append(f"SVS measured coverage {coverage:.2f}<0.60")
    if onset_median is None or onset_median > 80.0:
        failures.append(f"onset median {onset_ms if (onset_ms := onset_median) is not None else 'unmeasured'}>80ms")
    if pitch_median is None or pitch_median > 45.0:
        failures.append(f"pitch median {pitch_median}>45c")
    result = {"audio": metrics, "acoustic": {**acoustic, "coverage": round(coverage, 3)}, "expected_duration_s": round(expected, 3), "failures": failures, "ok": not failures}
    if asr_language:
        expected_tokens = [item for item in lyrics if item != "-"]
        result["asr"] = asr_score(output, expected_tokens, asr_language)
        if not result["asr"].get("ok"):
            result["failures"].append("ASR loopback<50%")
            result["ok"] = False
    return result


def run_svs_matrix() -> dict:
    cases = [
        ("zh", "zh", list("你好世界唱一首歌"), reference_for("zh"), {}, "zh"),
        ("en", "en", "hello world sing a clear song today now".split(), reference_for("en"), {}, "en"),
        ("yue", "yue", list("你好世界唱一首歌"), reference_for("yue"), {}, None),
        ("mixed", "mixed", ["你", "hello", "世", "world", "唱", "sing", "歌", "now"], reference_for("mixed"), {}, None),
        ("mixed_yue", "mixed-yue", ["你", "hello", "世", "world", "唱", "sing", "歌", "now"], reference_for("yue"), {}, None),
        ("melisma", "zh", ["你", "好", "世", "-", "界", "唱", "-", "歌"], reference_for("zh"), {}, None),
        ("pitch_envelope", "zh", list("你好世界唱一首歌"), reference_for("zh"), {"envelope": True, "vibrato": True}, None),
        ("unison2", "zh", list("你好世界唱一首歌"), reference_for("zh"), {"unison": True}, None),
        ("clip_local_gap", "zh", list("你好世界唱一首歌"), reference_for("zh"), {"gap": True}, None),
    ]
    results = {}
    for name, language, lyrics, reference, kwargs, asr_language in cases:
        try:
            results[name] = render_svs_case(name, language, lyrics, reference, asr_language=asr_language, **kwargs)
        except Exception as exc:
            results[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "traceback_tail": traceback.format_exc()[-2000:]}
    return {"ok": all(item.get("ok") for item in results.values()), "cases": results}


def run_svc_matrix() -> dict:
    source = OUT / "svs" / "en.wav"
    if not source.exists():
        source = EXAMPLE / "svc_target_demo.mp3"
    reference = EXAMPLE / "svc_prompt_demo.mp3"
    engine = SoulXSingerEngine(device="cuda")
    rows = {}
    for name, kwargs in {
        "preserve": {"pitch_shift": 0, "auto_shift": False},
        "auto_shift": {"pitch_shift": 0, "auto_shift": True},
        "plus3": {"pitch_shift": 3, "auto_shift": False},
    }.items():
        output = OUT / "svc" / f"{name}.wav"
        engine.convert_voice(source, reference, output, **kwargs)
        rows[name] = audio_metrics(output)
    corr = correlation(source, OUT / "svc" / "preserve.wav")
    shift = pitch_shift_cents(OUT / "svc" / "preserve.wav", OUT / "svc" / "plus3.wav")
    failures = []
    for row in rows.values():
        failures.extend(row["failures"])
    if corr is None or corr >= 0.95:
        failures.append(f"SVC preserve correlation {corr}>=0.95")
    if shift is None or not 240.0 <= shift <= 360.0:
        failures.append(f"SVC +3st measured shift {shift} outside 240-360c")
    return {"ok": not failures, "rows": rows, "input_preserve_correlation": corr, "plus3_shift_cents": shift, "failures": failures}


def run_ace_matrix() -> dict:
    engine = ACEStepEngine(device="cuda")
    out = OUT / "ace"
    rows = {}
    vocal = OUT / "svs" / "zh.wav"
    if not vocal.exists():
        vocal = EXAMPLE / "zh_target.mp3"
    bgm = out / "vocal2bgm.wav"
    engine.vocal_to_bgm(vocal, bgm, "bright pop backing with drums bass and strings", 4.0, BPM, track_classes=["drums", "bass", "strings"])
    rows["vocal2bgm"] = audio_metrics(bgm, 4.0, 1.5)
    layer = out / "instrument_layer.wav"
    engine.instrument_layer(vocal, layer, "drums", "bright pop drums", 4.0, BPM)
    rows["instrument_layer"] = audio_metrics(layer, 4.0, 1.5)
    extract = out / "extract_vocals.wav"
    engine.extract_stem(bgm, extract, "vocals")
    rows["extract_stem"] = audio_metrics(extract)
    cover = out / "cover.wav"
    engine.cover_generate(bgm, cover, "polished electronic pop cover", 0.4)
    rows["cover"] = audio_metrics(cover)
    repaint = out / "repaint.wav"
    engine.repaint(bgm, repaint, 1.0, 3.0, "bright pop backing", lyrics="[verse]\nla la la", repaint_strength=0.65)
    rows["repaint"] = audio_metrics(repaint)
    text = out / "text2music.wav"
    # Eight seconds is long enough for human rhythm/melody review while still
    # exercising the adapter's sub-10s safe-generation path.
    engine.text_to_music(text, "short bright pop song with clear rhythm", 8.0, BPM, lyrics="[verse]\nla la la la")
    rows["text2music"] = audio_metrics(text, 8.0, 1.5)
    outside = correlation(bgm, repaint, 0.0, 0.9)
    inside = correlation(bgm, repaint, 1.05, 2.9)
    failures = []
    for row in rows.values():
        failures.extend(row["failures"])
    if outside is None or outside < 0.85:
        failures.append(f"repaint outside correlation {outside}<0.85")
    if inside is not None and inside >= 0.85:
        failures.append(f"repaint inside unchanged corr {inside}>=0.85")
    return {"ok": not failures, "rows": rows, "repaint_outside_correlation": outside, "repaint_inside_correlation": inside, "failures": failures}


def run_piper() -> dict:
    output = OUT / "speech" / "piper.wav"
    PiperSpeechEngine(OUT / "speech" / "voices").synthesize(output, "@en_US-lessac-medium Hello there. @zh_CN-huayan-medium 你好，世界。", "en_US-lessac-medium", 1.0)
    metrics = audio_metrics(output)
    return {"ok": metrics["ok"], "audio": metrics}


def run_demucs() -> dict:
    vocal = OUT / "svs" / "zh.wav"
    bgm = OUT / "ace" / "vocal2bgm.wav"
    source = EXAMPLE / "music.mp3"
    if vocal.exists() and bgm.exists():
        vocal_mono, vocal_sr = mono_audio(vocal)
        bgm_mono, bgm_sr = mono_audio(bgm)
        if bgm_sr != vocal_sr:
            bgm_mono = resample_linear(bgm_mono, bgm_sr, vocal_sr)
        length = min(len(vocal_mono), len(bgm_mono), int(5 * vocal_sr))
        mixture = vocal_mono[:length] * 0.8 + bgm_mono[:length] * 0.35
        source = OUT / "demucs" / "separation_input.wav"
        sf.write(str(source), mixture, vocal_sr, subtype="PCM_16")
    vocals, accompaniment = DemucsStemSeparator().separate(source, OUT / "demucs")
    rows = {"vocals": audio_metrics(vocals), "accompaniment": audio_metrics(accompaniment)}
    failures = rows["vocals"]["failures"] + rows["accompaniment"]["failures"]
    return {"ok": not failures, "source": str(source), "rows": rows, "failures": failures}


def run_midi_ddsp() -> dict:
    if is_windows() and shutil.which("bash") is None:
        return {"ok": False, "blocked": "optional legacy MIDI-DDSP setup script requires Linux/WSL bash"}
    setup = ROOT / "scripts" / "setup_midi_ddsp.sh"
    attempts = []
    for attempt in (1, 2):
        if not setup.exists():
            attempts.append({"attempt": attempt, "ok": False, "error": "setup script missing"})
            break
        completed = subprocess.run(
            ["bash", str(setup)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
            check=False,
        )
        attempts.append({"attempt": attempt, "returncode": completed.returncode, "tail": (completed.stdout + completed.stderr)[-1200:]})
        if completed.returncode == 0:
            break
    executable = ROOT / ("engines/midi-ddsp-venv/Scripts/midi_ddsp_synthesize.exe" if is_windows() else "engines/midi-ddsp-venv/bin/midi_ddsp_synthesize")
    if executable.exists():
        probe = subprocess.run(
            [str(executable), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        return {"ok": probe.returncode == 0, "attempts": attempts, "probe_tail": (probe.stdout + probe.stderr)[-800:]}
    return {"ok": False, "blocked": "MIDI-DDSP executable unavailable after at most two install attempts", "attempts": attempts}


def http_json(method: str, url: str, payload: dict | None = None, timeout: int = 30) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def http_download(url: str, output: Path, timeout: int = 300) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=timeout) as response:
        output.write_bytes(response.read())
    if not output.exists() or output.stat().st_size <= 44:
        raise RuntimeError(f"download produced no file: {url}")
    return output


def http_upload_clip(url: str, audio_path: Path, start_ticks: int = 0, timeout: int = 60) -> dict:
    boundary = "openace-upload-boundary"
    filename = audio_path.name.encode()
    parts = []
    for name, value in {"start_ticks": str(start_ticks)}.items():
        parts.extend([
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
            value.encode() + b"\r\n",
        ])
    parts.extend([
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="file"; filename="{filename.decode()}"\r\n'.encode(),
        b"Content-Type: audio/wav\r\n\r\n",
        audio_path.read_bytes() + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ])
    request = urllib.request.Request(url, data=b"".join(parts), method="POST", headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def wait_job(base: str, job_id: str, timeout_s: int = 1800) -> dict:
    deadline = time.time() + timeout_s
    last = {}
    while time.time() < deadline:
        last = http_json("GET", f"{base}/api/jobs/{job_id}", timeout=20)
        if last.get("status") in {"completed", "failed", "canceled"}:
            return last
        time.sleep(2.0)
    raise TimeoutError(f"job {job_id} did not finish; last={last}")


def run_http_chain() -> dict:
    port = 8877
    base = f"http://127.0.0.1:{port}"
    data_dir = OUT / "http_data"
    shutil.rmtree(data_dir, ignore_errors=True)
    env = utf8_subprocess_env()
    env.pop("OPENACE_CI_SYNTH_FIXTURE", None)
    env["BDF_STUDIO_DATA_DIR"] = str(data_dir)
    env["OPENACE_PORT"] = str(port)
    log = open(OUT / "http_server.log", "w", encoding="utf-8")
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "bdf_studio.server.app:app", "--host", "127.0.0.1", "--port", str(port)], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    statuses = []
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                health = http_json("GET", f"{base}/api/health", timeout=2)
                if health.get("ok"):
                    break
            except Exception:
                time.sleep(0.5)
        else:
            raise RuntimeError("HTTP server did not become healthy")
        project = http_json("POST", f"{base}/api/projects", {"title": "gpu-http-acceptance"})
        project_id = project["id"]
        track = http_json("POST", f"{base}/api/projects/{project_id}/tracks", {"name": "vocal", "type": "vocal", "language": "zh"})
        track_id = track["id"]
        request = urllib.request.Request(f"{base}/api/projects/{project_id}/tracks/{track_id}", data=json.dumps({"reference_voice_path": str(reference_for("zh"))}).encode(), method="PATCH", headers={"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=10).read()
        lyrics = list("你好世界唱一首歌")
        pitches = [60, 62, 64, 65, 67, 65, 62, 60]
        for index, (lyric, pitch) in enumerate(zip(lyrics, pitches, strict=True)):
            start = index * QUARTER + (QUARTER * 6 if index >= 4 else 0)
            http_json("POST", f"{base}/api/projects/{project_id}/tracks/{track_id}/notes", {"start_ticks": start, "duration_ticks": QUARTER, "pitch": pitch, "lyric": lyric})
        svs_job = http_json("POST", f"{base}/api/projects/{project_id}/render/vocal", {"track_id": track_id})
        finished_svs = wait_job(base, svs_job["id"])
        statuses.append({"mode": "svs_score", "status": finished_svs.get("status"), "engine": finished_svs.get("engine"), "fixture": finished_svs.get("fixture"), "vocal_render_mode": finished_svs.get("vocal_render_mode")})
        if finished_svs.get("status") != "completed":
            raise RuntimeError(f"server SVS failed: {finished_svs.get('error')}")
        vocal_path = finished_svs.get("output_path")
        bgm_job = http_json("POST", f"{base}/api/projects/{project_id}/render/vocal2bgm", {"track_id": track_id, "source_audio": vocal_path, "caption": "bright pop backing", "music_track_classes": ["drums", "bass"]})
        text_job = http_json("POST", f"{base}/api/projects/{project_id}/render/text2music", {"caption": "short bright pop bed", "lyrics": "[Instrumental]", "duration_seconds": 4.0, "arrangement_start_ticks": 0})
        seen = set()
        while True:
            a = http_json("GET", f"{base}/api/jobs/{bgm_job['id']}", timeout=10).get("status")
            b = http_json("GET", f"{base}/api/jobs/{text_job['id']}", timeout=10).get("status")
            seen.add(f"{a}/{b}")
            if a in {"completed", "failed", "canceled"} and b in {"completed", "failed", "canceled"}:
                break
            if len(seen) > 200:
                raise TimeoutError("parallel music jobs did not finish")
            time.sleep(2)
        finished_bgm = wait_job(base, bgm_job["id"], 60)
        finished_text = wait_job(base, text_job["id"], 60)
        statuses.append({"mode": "vocal2bgm", "status": finished_bgm.get("status"), "error": finished_bgm.get("error")})
        statuses.append({"mode": "text2music", "status": finished_text.get("status"), "error": finished_text.get("error")})
        if finished_bgm.get("status") != "completed":
            raise RuntimeError(f"server vocal2bgm failed: {finished_bgm.get('error')}")
        extra_failures = []
        text_metrics = None
        text_output = finished_text.get("output_path")
        if text_output and Path(text_output).exists():
            text_metrics = audio_metrics(Path(text_output), 4.0, 1.0)
            if not text_metrics.get("ok"):
                extra_failures.extend(f"http text2music {failure}" for failure in text_metrics.get("failures", []))
        else:
            extra_failures.append("http text2music output missing")
        layer_metrics = None
        enhancer_metrics = None
        layer_clip_evidence = {}
        enhancer_clip_evidence = {}
        bgm_output = finished_bgm.get("output_path")
        if not bgm_output or not Path(bgm_output).exists():
            extra_failures.append("vocal2bgm output missing for downstream HTTP music jobs")
        else:
            imported = http_upload_clip(f"{base}/api/projects/{project_id}/clips/import", Path(bgm_output), start_ticks=0)
            source_clip = imported["clip"]
            layer_job = http_json("POST", f"{base}/api/projects/{project_id}/render/instrument-layer", {"clip_id": source_clip["id"], "start_s": 1.0, "end_s": 3.0, "caption": "bright pop drums", "music_track": "drums"})
            enhancer_job = http_json("POST", f"{base}/api/projects/{project_id}/render/music-enhance", {"start_s": 0.0, "end_s": 3.0, "caption": "polished bright pop enhancement", "cover_strength": 0.45})
            finished_layer = wait_job(base, layer_job["id"])
            finished_enhancer = wait_job(base, enhancer_job["id"])
            statuses.append({"mode": "instrument_layer_time_selection", "status": finished_layer.get("status"), "error": finished_layer.get("error")})
            statuses.append({"mode": "music_enhance", "status": finished_enhancer.get("status"), "error": finished_enhancer.get("error")})
            if finished_layer.get("status") != "completed":
                extra_failures.append(f"server time-selected instrument layer failed: {finished_layer.get('error')}")
            elif finished_layer.get("output_path"):
                layer_metrics = audio_metrics(Path(finished_layer["output_path"]), 2.0, 0.75)
                extra_failures.extend(layer_metrics["failures"])
            if finished_enhancer.get("status") != "completed":
                extra_failures.append(f"server music enhancer failed: {finished_enhancer.get('error')}")
            elif finished_enhancer.get("output_path"):
                enhancer_metrics = audio_metrics(Path(finished_enhancer["output_path"]), 3.0, 0.75)
                extra_failures.extend(enhancer_metrics["failures"])
            layer_clip_evidence = {"job_id": layer_job["id"], "source_clip_id": source_clip["id"], "expected_start_ticks": QUARTER * 2, "expected_duration_ticks": QUARTER * 4}
            enhancer_clip_evidence = {"job_id": enhancer_job["id"], "expected_start_ticks": 0, "expected_duration_ticks": QUARTER * 6}
        wav_path = http_download(f"{base}/api/projects/{project_id}/export/wav", OUT / "http_export.wav")
        mp4_path = http_download(f"{base}/api/projects/{project_id}/export/mp4", OUT / "http_export.mp4")
        wav_metrics = audio_metrics(wav_path) if wav_path.exists() else {"ok": False, "failures": ["missing exported wav"]}
        video_probe = (
            subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(mp4_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if mp4_path.exists()
            else None
        )
        project_state = http_json("GET", f"{base}/api/projects/{project_id}", timeout=10)
        vocal_track = next(item for item in project_state["tracks"] if item["id"] == track_id)
        diagnostics = {
            "render_path": vocal_track.get("render_path"),
            "vocal_render_mode": vocal_track.get("vocal_render_mode"),
            "render_fingerprint_present": bool(vocal_track.get("render_fingerprint")),
            "diagnostic_exists": bool(finished_svs.get("diagnostic_path") and Path(finished_svs["diagnostic_path"]).exists()),
            "metrics_exists": bool(finished_svs.get("acoustic_metrics_path") and Path(finished_svs["acoustic_metrics_path"]).exists()),
        }
        failures = list(extra_failures)
        if layer_clip_evidence:
            layer_clip = next((clip for track in project_state["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") == layer_clip_evidence["job_id"]), None)
            layer_clip_evidence["actual"] = layer_clip
            if layer_clip is None or layer_clip.get("start_ticks") != layer_clip_evidence["expected_start_ticks"] or abs((layer_clip.get("duration_ticks") or 0) - layer_clip_evidence["expected_duration_ticks"]) > 24:
                failures.append("time-selected instrument layer clip missing or incorrectly placed")
        if enhancer_clip_evidence:
            enhancer_clip = next((clip for track in project_state["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") == enhancer_clip_evidence["job_id"]), None)
            enhancer_clip_evidence["actual"] = enhancer_clip
            if enhancer_clip is None or enhancer_clip.get("start_ticks") != enhancer_clip_evidence["expected_start_ticks"] or abs((enhancer_clip.get("duration_ticks") or 0) - enhancer_clip_evidence["expected_duration_ticks"]) > 24:
                failures.append("music enhancer clip missing or incorrectly placed")
        if vocal_track.get("vocal_render_mode") != "clip_local":
            failures.append(f"server vocal_render_mode={vocal_track.get('vocal_render_mode')} not clip_local")
        if not wav_metrics.get("ok"):
            failures.extend(wav_metrics.get("failures", []))
        if abs(float(wav_metrics.get("integrated_lufs", -120.0)) + 14.0) > 1.5:
            failures.append(f"export loudness {wav_metrics.get('integrated_lufs')} LUFS not within 1.5 of -14")
        if video_probe is None or video_probe.returncode != 0:
            failures.append("karaoke mp4 export missing/unreadable")
        if not diagnostics["diagnostic_exists"] or not diagnostics["metrics_exists"]:
            failures.append("server diagnostic or acoustic metrics missing")
        return {"ok": not failures, "jobs": statuses, "parallel_status_observations": sorted(seen)[:20], "wav_export": wav_metrics, "mp4_path": str(mp4_path), "diagnostics": diagnostics, "text2music": text_metrics, "time_selected_layer": {"audio": layer_metrics, "clip": layer_clip_evidence}, "music_enhancer": {"audio": enhancer_metrics, "clip": enhancer_clip_evidence}, "failures": failures}
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        log.close()
        still_up = False
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=2):
                still_up = True
        except urllib.error.HTTPError:
            still_up = True
        except Exception:
            still_up = False
        if still_up:
            raise RuntimeError("HTTP server did not shut down cleanly")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=["svs", "svc", "ace", "speech", "demucs", "midi-ddsp", "http"], nargs="*")
    args = parser.parse_args()
    os.environ.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)
    os.environ.pop("OPENACE_CI_SYNTH_FIXTURE", None)
    for child in ("svs", "svc", "ace", "speech", "demucs"):
        (OUT / child).mkdir(parents=True, exist_ok=True)
    runner = Runner(OUT)
    existing_report = OUT / "report.json"
    if existing_report.exists():
        try:
            runner.results = json.loads(existing_report.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            runner.results = {}
    wanted = set(args.only or ["svs", "svc", "ace", "speech", "demucs", "midi-ddsp", "http"])
    if "svs" in wanted:
        runner.stage("svs_matrix", run_svs_matrix)
    if "svc" in wanted:
        runner.stage("svc_matrix", run_svc_matrix)
    if "ace" in wanted:
        runner.stage("ace_matrix", run_ace_matrix)
    if "speech" in wanted:
        runner.stage("piper_real", run_piper)
    if "demucs" in wanted:
        runner.stage("demucs_real", run_demucs)
    if "midi-ddsp" in wanted:
        runner.stage("midi_ddsp_optional", run_midi_ddsp)
    if "http" in wanted:
        runner.stage("http_server_chain", run_http_chain)
    ok = all(row.get("ok") for row in runner.results.values())
    summary = {"ok": ok, "stages": {key: {"ok": row.get("ok"), "seconds": row.get("seconds"), "error": row.get("error"), "failures": row.get("failures")} for key, row in runner.results.items()}}
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

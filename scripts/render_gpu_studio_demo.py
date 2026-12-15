#!/usr/bin/env python3
"""Musicality-first real-GPU studio demo renderer for OpenACE.

Demonstrates pure F-major solo singing using automatic Score control (`--control score`),
clip-local consonant pre-roll protection, polyphase 24k->48k export resampling,
studio vocal EQ/de-esser/compressor/reverb mixing, and cohesive ACE-Step Vocal2BGM
accompaniment without conflicting stems.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
# Editable installs can place ROOT after site-packages, where nemo_toolkit's
# top-level "scripts" package would otherwise shadow this repository package.
sys.path.insert(0, str(ROOT))

from bdf_studio.core.audio import read_audio, resample_audio  # noqa: E402
from bdf_studio.core.demo_projects import (  # noqa: E402
    BAR,
    CLIP_TICKS,
    DEMO_LYRIC_PHRASES,
    DEMO_LYRICS,
    INTRO_BARS,
    NUM_CLIPS,
    STUDIO_DEMO_BGM_CAPTION,
    STUDIO_DEMO_TITLE,
    balance_studio_demo_mix,
)
from bdf_studio.core.demo_projects import build_studio_demo_project as _build_studio_demo_project  # noqa: E402
from bdf_studio.core.diagnostics import (  # noqa: E402
    extract_f0,
    rendered_vocal_acoustic_metrics,
    write_acoustic_metrics,
    write_diagnostic,
)
from bdf_studio.core.models import Project  # noqa: E402
from bdf_studio.core.vocal_rendering import build_vocal_clip_render_plan  # noqa: E402
from bdf_studio.engines.soulx import resolve_soulx_control_mode  # noqa: E402
from bdf_studio.exporters.master import export_master_wav  # noqa: E402
from bdf_studio.importers.audio import transcribe_lyric_words  # noqa: E402
from scripts import verify_gpu_longform as longform  # noqa: E402

REFERENCE_ZH = ROOT / "external/SoulX-Singer/example/audio/zh_prompt.mp3"
DOCS_OUT = ROOT / "docs" / "gpu_studio_demo"
WORK_OUT = ROOT / "artifacts" / "gpu_studio_demo_work"

__all__ = [
    "BAR",
    "CLIP_TICKS",
    "DEMO_LYRIC_PHRASES",
    "DEMO_LYRICS",
    "INTRO_BARS",
    "NUM_CLIPS",
    "build_studio_demo_project",
]


def build_studio_demo_project(
    project_id: str | None = None,
    reference_voice_path: str | None = None,
) -> Project:
    """Build the F-major Studio Demo wired to the real SoulX reference voice."""
    return _build_studio_demo_project(
        project_id=project_id,
        reference_voice_path=reference_voice_path or str(REFERENCE_ZH),
    )


def asr_studio_demo(path: Path) -> dict[str, Any]:
    expected = sorted(set(DEMO_LYRICS))
    os.environ.setdefault("BDF_STUDIO_WHISPER_MODEL", "medium")
    model_name = os.environ["BDF_STUDIO_WHISPER_MODEL"]
    try:
        words, detected = transcribe_lyric_words(path, "zh")
        transcript = "".join(str(word.get("text", word.get("word", ""))) for word in words).replace(" ", "")
        hits = sum(1 for token in expected if token in transcript)
        score = hits / len(expected)
        return {
            "ok": score >= 0.5,
            "score": round(score, 3),
            "hits": hits,
            "total": len(expected),
            "transcript": transcript,
            "detected_language": detected,
            "model": model_name,
            "threshold": 0.5,
        }
    except Exception as exc:
        return {"ok": False, "error": repr(exc), "model": model_name, "threshold": 0.5}


def hf_band_ratios(path: Path, *, target_sr: int | None = None) -> dict[str, float]:
    data, sr = read_audio(path)
    if target_sr is not None and sr != target_sr:
        data = resample_audio(data, sr, target_sr)
        sr = target_sr
    samples = data.mean(axis=1) if data.ndim > 1 else data
    if not len(samples):
        return {"sample_rate": float(sr), "ratio_6_12khz": 0.0, "ratio_12_20khz": 0.0}
    spec = np.abs(np.fft.rfft(samples)) ** 2
    freqs = np.fft.rfftfreq(len(samples), 1.0 / sr)
    total = float(spec.sum()) + 1e-12
    e_6_12 = float(spec[(freqs >= 6000.0) & (freqs < 12000.0)].sum()) / total
    e_12_20 = float(spec[(freqs >= 12000.0) & (freqs <= 20000.0)].sum()) / total
    return {
        "sample_rate": float(sr),
        "ratio_6_12khz": round(e_6_12, 6),
        "ratio_12_20khz": round(e_12_20, 6),
    }


def run_studio_demo_chain(base: str, work: Path) -> dict[str, Any]:
    project_id = longform.create_project(base, STUDIO_DEMO_TITLE)
    project = build_studio_demo_project(project_id)
    longform.put_project(base, project)
    vocal_track = project.tracks[0]
    vocal_start = BAR * INTRO_BARS
    clip_starts = [vocal_start + idx * CLIP_TICKS for idx in range(NUM_CLIPS)]
    timeline = {
        f"clip{idx + 1}_start_s": round(project.ticks_to_seconds(start), 3)
        for idx, start in enumerate(clip_starts)
    }
    timeline["phrase1_frame_s"] = round(project.ticks_to_seconds(clip_starts[0] + 960), 2)
    timeline["chorus_frame_s"] = round(project.ticks_to_seconds(clip_starts[3] + 960), 2)
    timeline["final_chorus_frame_s"] = round(project.ticks_to_seconds(clip_starts[5] + 4320), 2)
    result: dict[str, Any] = {
        "project_id": project_id,
        "jobs": {},
        "timeline": timeline,
    }

    vocal_job = longform.submit_and_wait(base, project_id, "vocal", {"track_id": vocal_track.id}, "Studio Demo SoulX natural score SVS", 10800)
    result["jobs"]["svs"] = vocal_job
    current = longform.fetch_project(base, project_id)
    vocal_state = next(track for track in current["tracks"] if track["id"] == vocal_track.id)
    vocal_render = vocal_state.get("render_path") or vocal_job.get("output_path")
    if not vocal_render or not Path(vocal_render).exists():
        raise RuntimeError("studio demo vocal render missing")
    result["vocal_render_path"] = vocal_render
    result["vocal_render_mode"] = vocal_state.get("vocal_render_mode")

    bgm_job = longform.submit_and_wait(
        base,
        project_id,
        "vocal2bgm",
        {
            "track_id": vocal_track.id,
            "caption": STUDIO_DEMO_BGM_CAPTION,
            "music_track_classes": ["keyboard", "bass", "strings", "drums"],
        },
        "Studio Demo ACE-Step vocal2bgm",
        10800,
    )
    result["jobs"]["vocal2bgm"] = bgm_job

    after_bgm = Project.model_validate(longform.fetch_project(base, project_id))
    balance_studio_demo_mix(after_bgm, bgm_job["id"])
    longform.put_project(base, after_bgm)

    master_work = work / "studio_demo_master.wav"
    mp4_work = work / "studio_demo_karaoke.mp4"
    longform.http_download(f"{base}/api/projects/{project_id}/export/wav", master_work, timeout=1200)
    longform.http_download(f"{base}/api/projects/{project_id}/export/mp4", mp4_work, timeout=1800)
    server_ass = sorted((work / "server_data" / "exports").glob("*.ass"), key=lambda path: path.stat().st_mtime, reverse=True)
    if server_ass:
        shutil.copy2(server_ass[0], mp4_work.with_suffix(".ass"))
    result["exports"] = {"master_wav": str(master_work), "karaoke_mp4": str(mp4_work)}
    return result


def karaoke_melisma_ass_audit(mp4_path: Path) -> dict[str, Any]:
    """Verify the generated ASS folds melisma continuation notes instead of printing '-'."""
    ass_path = mp4_path.with_suffix(".ass")
    if not ass_path.exists():
        return {"ok": False, "ass_path": str(ass_path), "error": "missing generated ASS subtitle file"}
    text = ass_path.read_text(encoding="utf-8")
    lyric_chunks = re.findall(r"\{\\kf\d+\}([^,{}\r\n]*)", text)
    hyphen_chunks = [chunk for chunk in lyric_chunks if chunk.strip() == "-"]
    return {
        "ok": not hyphen_chunks,
        "ass_path": str(ass_path),
        "lyric_chunk_count": len(lyric_chunks),
        "hyphen_chunk_count": len(hyphen_chunks),
    }


def studio_mix_clarity_comparison(project: Project, bgm_track, work: Path) -> dict[str, Any]:
    """Compare lyric intelligibility of the current pocket mix with the previous 0.66/no-EQ mix.

    Both masters are re-rendered from the exact same freshly generated vocal and BGM
    inputs, so the comparison isolates the mix change rather than stochastic ACE-Step
    output variation. faster-whisper hit rate is an objective intelligibility proxy,
    not a substitute for final human listening.
    """
    outdir = work / "clarity_compare"
    outdir.mkdir(parents=True, exist_ok=True)
    variants: dict[str, tuple[Project, str]] = {}
    current = project.model_copy(deep=True)
    variants["pocket_v056_eq"] = (current, "current 0.56 + vocal-pocket EQ")
    previous = project.model_copy(deep=True)
    previous_bgm = next(track for track in previous.tracks if track.id == bgm_track.id)
    previous_bgm.volume = 0.66
    previous_bgm.effects = []
    variants["previous_v066_no_eq"] = (previous, "previous 0.66 without vocal-pocket EQ")

    rows: dict[str, Any] = {}
    for key, (variant, label) in variants.items():
        wav = outdir / f"{key}.wav"
        export_master_wav(variant, wav)
        rows[key] = {
            "label": label,
            "asr": asr_studio_demo(wav),
        }
    current_hits = int(rows["pocket_v056_eq"]["asr"].get("hits") or 0)
    previous_hits = int(rows["previous_v066_no_eq"]["asr"].get("hits") or 0)
    total = int(rows["pocket_v056_eq"]["asr"].get("total") or 0)
    hit_delta = current_hits - previous_hits
    score_delta = round((current_hits - previous_hits) / total, 3) if total else 0.0
    return {
        "ok": hit_delta > 0,
        "metric": "faster-whisper lyric-token hits on the full master mix; identical vocal/BGM inputs, only mix settings differ",
        "hit_delta": hit_delta,
        "score_delta": score_delta,
        "rows": rows,
    }


def analyze_studio_demo(chain: dict[str, Any], work: Path) -> dict[str, Any]:
    failures: list[str] = []
    master = Path(chain["exports"]["master_wav"])
    vocal = Path(chain["vocal_render_path"])
    mp4 = Path(chain["exports"]["karaoke_mp4"])
    master_metrics = longform.multichannel_metrics(master)
    failures.extend("master " + item for item in longform.metric_failures(master_metrics))
    ffmpeg_master = longform._ffmpeg_loudness_measurement(master)
    if abs(ffmpeg_master["input_i"] + 14.0) > 0.3:
        failures.append(f"master loudness {ffmpeg_master['input_i']:.2f} outside -14±0.3 LUFS")
    if ffmpeg_master["input_tp"] >= -1.0:
        failures.append(f"master true peak {ffmpeg_master['input_tp']:.2f} >= -1.0 dBTP")

    vocal_metrics = longform.multichannel_metrics(vocal)
    failures.extend("vocal " + item for item in longform.metric_failures(vocal_metrics))
    project = Project.model_validate(longform.fetch_project(chain["base"], chain["project_id"]))
    vocal_track = project.tracks[0]
    times, f0 = extract_f0(vocal)
    acoustic = rendered_vocal_acoustic_metrics(
        project,
        vocal_track.notes,
        times,
        f0,
        pitch_automation=vocal_track.active_vocal_automation().pitch_cents,
    )
    write_acoustic_metrics(work / "studio_demo_vocal_acoustic_metrics.json", acoustic)
    pitch_median = acoustic.get("pitch", {}).get("median_abs_error_cents")
    if pitch_median is None or pitch_median > 45.0:
        failures.append(f"F0 median pitch error {pitch_median} >45 cents/unmeasured")
    xray = work / "studio_demo_vocal_xray.png"
    vocal_mono, vocal_sr = longform.mono(vocal)
    write_diagnostic(
        xray,
        project,
        vocal_track.notes,
        vocal_mono,
        vocal_sr,
        (times, f0),
        "OpenACE Studio Demo: SoulX solo vocal + clip-local preroll + polyphase export",
        pitch_automation=vocal_track.active_vocal_automation().pitch_cents,
    )

    asr = asr_studio_demo(vocal)
    if not asr.get("ok"):
        failures.append("studio demo vocal ASR intelligibility below threshold")

    dry_end = project.ticks_to_seconds(max(note.end_ticks for note in vocal_track.notes))
    tail = longform.tail_metrics(master, dry_end)
    failures.extend(tail.get("failures", []))

    timeline = chain.get("timeline") or {}
    seam_times = [float(timeline[f"clip{idx}_start_s"]) for idx in range(2, NUM_CLIPS + 1)]
    seams = longform.seam_metrics(master, seam_times)
    if not seams["ok"]:
        failures.append("hard click/discontinuity detected at a clip boundary seam")

    soulx_control_modes = {
        spec.clip.name: resolve_soulx_control_mode(spec.track)
        for spec in build_vocal_clip_render_plan(project, vocal_track)
    }
    if len(soulx_control_modes) != NUM_CLIPS or any(mode != "score" for mode in soulx_control_modes.values()):
        failures.append(f"expected --control score on all {NUM_CLIPS} demo clips, got {soulx_control_modes}")

    clip_prerolls = {
        clip.name: round(float(getattr(clip, "render_preroll_seconds", 0.0) or 0.0), 4)
        for clip in vocal_track.vocal_clips
    }
    if len(clip_prerolls) != NUM_CLIPS or any(val < 0.095 for val in clip_prerolls.values()):
        failures.append(f"expected clip-local preroll >= 0.095s on all {NUM_CLIPS} clips, got {clip_prerolls}")

    clip_onset_rms_db: dict[str, float] = {}
    for clip in vocal_track.vocal_clips:
        t_onset = float(project.ticks_to_seconds(clip.start_ticks))
        a = max(0, int(round((t_onset - 0.06) * vocal_sr)))
        b = min(len(vocal_mono), int(round((t_onset + 0.30) * vocal_sr)))
        seg = vocal_mono[a:b]
        rms = float(np.sqrt(np.mean(np.square(seg)))) if len(seg) else 0.0
        rms_db = round(20.0 * float(np.log10(max(rms, 1e-9))), 2)
        clip_onset_rms_db[clip.name] = rms_db
        if rms_db <= -34.0:
            failures.append(f"clip '{clip.name}' onset too quiet ({rms_db} dB <= -34 dB)")

    hf_audit = {
        "vocal_upsampled_48k": hf_band_ratios(vocal, target_sr=48000),
        "master_48k": hf_band_ratios(master),
    }

    probe = longform.ffprobe_json(mp4)
    video_stream = next((stream for stream in probe.get("streams", []) if stream.get("codec_type") == "video"), {})
    audio_stream = next((stream for stream in probe.get("streams", []) if stream.get("codec_type") == "audio"), {})
    mp4_duration = float(probe.get("format", {}).get("duration") or 0.0)
    duration_delta = abs(mp4_duration - master_metrics["duration_s"])
    video = {
        "duration_s": round(mp4_duration, 4),
        "master_duration_s": master_metrics["duration_s"],
        "duration_delta_s": round(duration_delta, 4),
        "width": video_stream.get("width"),
        "height": video_stream.get("height"),
        "video_codec": video_stream.get("codec_name"),
        "audio_codec": audio_stream.get("codec_name"),
        "frame_rate": video_stream.get("avg_frame_rate"),
    }
    if video["width"] != 1920 or video["height"] != 1080:
        failures.append("karaoke MP4 is not 1920x1080")
    if duration_delta > 0.08:
        failures.append(f"karaoke MP4/audio duration delta {duration_delta:.3f}s >0.08s")

    svs_message = str(chain.get("jobs", {}).get("svs", {}).get("message") or "")
    cache_reuse_match = re.search(r"(\d+) cache reuse\(s\)", svs_message)
    cache_reuses = int(cache_reuse_match.group(1)) if cache_reuse_match else None
    if cache_reuses != 0:
        failures.append(f"studio demo SVS cache reuse count is {cache_reuses}, expected 0")

    bgm_job_id = str(chain.get("jobs", {}).get("vocal2bgm", {}).get("id") or "")
    bgm_track = next(
        (
            track
            for track in project.tracks
            if track.created_by_job_id == bgm_job_id or any(clip.created_by_job_id == bgm_job_id for clip in track.clips)
        ),
        None,
    )
    bgm_mix_audit: dict[str, Any] = {"ok": False, "error": "vocal2bgm track not found"}
    if bgm_track is not None:
        eq = next((effect.eq3 for effect in bgm_track.effects if effect.type == "eq3" and effect.eq3 is not None), None)
        bgm_mix_audit = {
            "ok": abs(float(bgm_track.volume) - 0.56) <= 1e-6
            and eq is not None
            and abs(float(eq.mid.frequency_hz) - 2400.0) <= 1e-6
            and abs(float(eq.mid.gain_db) + 2.0) <= 1e-6,
            "track_id": bgm_track.id,
            "volume": bgm_track.volume,
            "mid_eq_frequency_hz": eq.mid.frequency_hz if eq is not None else None,
            "mid_eq_gain_db": eq.mid.gain_db if eq is not None else None,
        }
    if not bgm_mix_audit["ok"]:
        failures.append(f"studio demo BGM vocal-pocket mix audit failed: {bgm_mix_audit}")

    mix_clarity: dict[str, Any] = {"ok": False, "error": "vocal2bgm track not found"}
    if bgm_track is not None:
        mix_clarity = studio_mix_clarity_comparison(project, bgm_track, work)
    if not mix_clarity.get("ok"):
        failures.append(f"studio demo vocal-clarity comparison did not improve over previous mix: {mix_clarity}")

    ass_audit = karaoke_melisma_ass_audit(mp4)
    if not ass_audit.get("ok"):
        failures.append(f"karaoke ASS melisma hyphen audit failed: {ass_audit}")

    return {
        "ok": not failures,
        "failures": failures,
        "master": {**master_metrics, "ffmpeg_loudness": ffmpeg_master},
        "vocal": vocal_metrics,
        "f0_acoustic": acoustic,
        "asr": asr,
        "tail": tail,
        "seams": seams,
        "soulx_control_modes": soulx_control_modes,
        "clip_preroll_seconds": clip_prerolls,
        "clip_onset_rms_db": clip_onset_rms_db,
        "vocal_12_20khz_ratio": hf_audit,
        "video": video,
        "svs_cache_reuses": cache_reuses,
        "bgm_mix_audit": bgm_mix_audit,
        "master_mix_clarity": mix_clarity,
        "karaoke_ass_audit": ass_audit,
        "dry_vocal_end_s": round(dry_end, 3),
        "xray_path": str(xray),
    }


def write_studio_demo_report(report: dict[str, Any]) -> None:
    DOCS_OUT.mkdir(parents=True, exist_ok=True)
    analysis = report.get("analysis", {})
    gpu = report.get("gpu", {})
    loud = analysis.get("master", {}).get("ffmpeg_loudness", {})
    video_delta = analysis.get("video", {}).get("duration_delta_s")
    clarity = analysis.get("master_mix_clarity", {})
    clarity_rows = clarity.get("rows", {})
    clarity_current = clarity_rows.get("pocket_v056_eq", {}).get("asr", {})
    clarity_previous = clarity_rows.get("previous_v066_no_eq", {}).get("asr", {})
    lines = [
        "# OpenACE Studio Demo 真实 GPU 自然演唱验收报告",
        "",
        f"- GPU：`{gpu.get('name', 'unknown')}`，总显存 `{gpu.get('memory_total', 'unknown')}`，驱动 `{gpu.get('driver_version', 'unknown')}`",
        f"- 工程时长/主混音时长：`{analysis.get('master', {}).get('duration_s', 'n/a')}` s",
        f"- 结论：`{'PASS' if report.get('ok') else 'FAIL'}`",
        "- 本演示全程未设置 `OPENACE_CI_SYNTH_FIXTURE`；F 大调流行抒情编曲走默认 `--control score` 自然人声路线（关闭 Unison 与房间双混响），搭配 EQ/De-Esser/压缩/Hall 轻混响、24k→48k 多相抗混叠重采样及 clip-local 首字 pre-roll 保护。",
        "- ACE-Step 伴奏 prompt 显式要求柔和圆润刷鼓攻击，并避免在四小节段落边界产生硬重拍军鼓/镲片瞬态，防止把自然伴奏边界误判为 clip 接缝爆音。",
        "",
        "## 核心客观门禁",
        "",
        "| 项目 | 实测 | 门禁 | 结果 |",
        "|---|---:|---:|---|",
        f"| Integrated loudness | {loud.get('input_i', float('nan')):.2f} LUFS | -14.0 ± 0.3 | {'PASS' if abs(float(loud.get('input_i', -99)) + 14.0) <= 0.3 else 'FAIL'} |",
        f"| True peak | {loud.get('input_tp', float('nan')):.2f} dBTP | < -1.0 | {'PASS' if float(loud.get('input_tp', 0)) < -1.0 else 'FAIL'} |",
        f"| F0 median error | {analysis.get('f0_acoustic', {}).get('pitch', {}).get('median_abs_error_cents')} cents | <= 45 | {'PASS' if (analysis.get('f0_acoustic', {}).get('pitch', {}).get('median_abs_error_cents') or 999) <= 45 else 'FAIL'} |",
        f"| ASR intelligibility | {analysis.get('asr', {}).get('score')} | >= 0.50 | {'PASS' if analysis.get('asr', {}).get('ok') else 'FAIL'} |",
        f"| Clip boundary seams | {analysis.get('seams', {}).get('worst_max_sample_step')} | < 0.22 | {'PASS' if analysis.get('seams', {}).get('ok') else 'FAIL'} |",
        f"| MP4 duration delta | {video_delta} s | <= 0.08 | {'PASS' if video_delta is not None and float(video_delta) <= 0.08 else 'FAIL'} |",
        f"| SVS cache reuses | {analysis.get('svs_cache_reuses')} | 0 | {'PASS' if analysis.get('svs_cache_reuses') == 0 else 'FAIL'} |",
        f"| BGM vocal-pocket mix | volume {analysis.get('bgm_mix_audit', {}).get('volume')}, 2400Hz {analysis.get('bgm_mix_audit', {}).get('mid_eq_gain_db')}dB | 0.56 / -2.0dB | {'PASS' if analysis.get('bgm_mix_audit', {}).get('ok') else 'FAIL'} |",
        f"| Master lyric ASR clarity | {clarity_current.get('hits')}/{clarity_current.get('total')} vs previous {clarity_previous.get('hits')}/{clarity_previous.get('total')} | improved | {'PASS' if clarity.get('ok') else 'FAIL'} |",
        f"| Karaoke melisma hyphens | {analysis.get('karaoke_ass_audit', {}).get('hyphen_chunk_count')} | 0 | {'PASS' if analysis.get('karaoke_ass_audit', {}).get('ok') else 'FAIL'} |",
        "",
        "## 音质专项诊断（Score Control + Pre-roll + 抗混叠高频能量）",
        "",
        "```json",
        json.dumps(
            {
                "soulx_control_modes": analysis.get("soulx_control_modes", {}),
                "clip_preroll_seconds": analysis.get("clip_preroll_seconds", {}),
                "clip_onset_rms_db": analysis.get("clip_onset_rms_db", {}),
                "vocal_12_20khz_ratio": analysis.get("vocal_12_20khz_ratio", {}),
            },
            ensure_ascii=False,
            indent=2,
        ),
        "```",
        "",
        "## 证据文件索引",
        "",
        "- `report.json`：完整机器可读指标与 job 信息。",
        "- `studio_demo_master_192k.mp3`：纯净独唱版完整主混音（192 kbps）。",
        "- `studio_demo_vocal_dry_192k.mp3`：SoulX 原始人声干声轨直接导出试听（未经伴奏混合与 Demucs 分离）。",
        "- `studio_demo_bgm_192k.mp3`：ACE-Step `vocal2bgm` 纯伴奏轨（192 kbps）。",
        "- `studio_demo_spectrogram.png`：主混音频谱图（用于核查 `12–20 kHz` 镜像抑制）。",
        "- `studio_demo_vocal_xray.png`：人声 F0 与音素对齐诊断。",
        "- `studio_demo_karaoke_*.png`：1080p 卡拉 OK MP4 关键帧截图。",
        "- `studio_demo_karaoke.ass`：实际烧录的卡拉 OK 字幕脚本（验证延音符折叠）。",
        "",
    ]
    (DOCS_OUT / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")


def reject_fixture_mode() -> None:
    fixture_mode = (os.environ.get("BDF_STUDIO_CI_SYNTH_FIXTURE") or os.environ.get("OPENACE_CI_SYNTH_FIXTURE"))
    os.environ.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)
    os.environ.pop("OPENACE_CI_SYNTH_FIXTURE", None)
    if fixture_mode == "1":
        raise RuntimeError("fixture mode is forbidden for real GPU studio demo")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8892)
    parser.add_argument("--keep-work", action="store_true")
    args = parser.parse_args()
    reject_fixture_mode()
    WORK_OUT.mkdir(parents=True, exist_ok=True)
    DOCS_OUT.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "fixture_mode": False,
        "gpu": longform.nvidia_gpu_info(),
        "failures": [],
    }
    process, _log_path = longform.start_server(WORK_OUT, args.port)
    base = f"http://127.0.0.1:{args.port}"
    try:
        longform.wait_health(base)
        diagnostics = longform.http_json("GET", f"{base}/api/system/diagnostics", timeout=30)
        diag_result = longform.validate_diagnostics(diagnostics)
        report["diagnostics_validation"] = diag_result
        if not diag_result["ok"]:
            raise RuntimeError("diagnostics not ready: " + "; ".join(diag_result["failures"]))
        chain = run_studio_demo_chain(base, WORK_OUT)
        chain["base"] = base
        report["chain"] = chain
        analysis = analyze_studio_demo(chain, WORK_OUT)
        report["analysis"] = analysis

        master = Path(chain["exports"]["master_wav"])
        vocal_dry = Path(chain["vocal_render_path"])
        bgm = Path(chain["jobs"]["vocal2bgm"]["output_path"])
        longform.encode_mp3(master, DOCS_OUT / "studio_demo_master_192k.mp3")
        longform.encode_mp3(vocal_dry, DOCS_OUT / "studio_demo_vocal_dry_192k.mp3")
        longform.encode_mp3(bgm, DOCS_OUT / "studio_demo_bgm_192k.mp3")
        longform.write_spectrogram(master, DOCS_OUT / "studio_demo_spectrogram.png")
        shutil.copy2(analysis["xray_path"], DOCS_OUT / "studio_demo_vocal_xray.png")
        shutil.copy2(Path(chain["exports"]["karaoke_mp4"]).with_suffix(".ass"), DOCS_OUT / "studio_demo_karaoke.ass")

        timeline = chain.get("timeline") or {}
        frame_times = [
            float(timeline["phrase1_frame_s"]),
            float(timeline["chorus_frame_s"]),
            float(timeline["final_chorus_frame_s"]),
        ]
        extracted = longform.extract_video_frames(Path(chain["exports"]["karaoke_mp4"]), DOCS_OUT, frame_times)
        keyframes = []
        for index, name in enumerate(extracted, 1):
            target = DOCS_OUT / f"studio_demo_karaoke_{index}.png"
            (DOCS_OUT / name).replace(target)
            keyframes.append(target.name)

        report["artifacts"] = {
            "master_mp3": "studio_demo_master_192k.mp3",
            "vocal_dry_mp3": "studio_demo_vocal_dry_192k.mp3",
            "bgm_mp3": "studio_demo_bgm_192k.mp3",
            "master_spectrogram": "studio_demo_spectrogram.png",
            "vocal_xray": "studio_demo_vocal_xray.png",
            "karaoke_keyframes": keyframes,
            "karaoke_ass": "studio_demo_karaoke.ass",
        }
        report["failures"] = list(analysis.get("failures", []))
        report["ok"] = not report["failures"]
        report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        (DOCS_OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        write_studio_demo_report(report)
        print(json.dumps({"ok": report["ok"], "failures": report["failures"], "report_md": str(DOCS_OUT / "REPORT.md")}, ensure_ascii=False))
        return 0 if report["ok"] else 1
    finally:
        process.terminate()
        try:
            process.wait(timeout=20)
        except Exception:
            process.kill()
        if not args.keep_work:
            shutil.rmtree(WORK_OUT, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())

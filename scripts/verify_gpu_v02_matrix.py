#!/usr/bin/env python3
"""Real-GPU v0.2.0 validation matrix for multilingual score SVS and ACE-Step editing.

The script never enables OPENACE_CI_SYNTH_FIXTURE. It drives the production HTTP
server on a physical NVIDIA GPU, renders short English/Cantonese/mixed-score vocal
phrases through the real SoulX chain, exercises ACE-Step repaint/lego/music-enhancer
through the service API, and writes compact listening/evidence files under
docs/gpu_v02_validation/.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bdf_studio.core.diagnostics import extract_f0, rendered_vocal_acoustic_metrics  # noqa: E402
from bdf_studio.core.models import AudioClip, Note, Project, TempoPoint, Track, TrackType, VocalClip  # noqa: E402
from bdf_studio.engines.acestep import (  # noqa: E402
    default_dcw_enabled_for_task,
    default_guidance_scale_for_task,
    default_inference_steps_for_task,
    default_shift_for_task,
)
from bdf_studio.engines.soulx import resolve_soulx_control_mode  # noqa: E402
from bdf_studio.importers.audio import transcribe_lyric_words  # noqa: E402
from scripts import verify_gpu_longform as longform  # noqa: E402

PPQ = 480
BAR = PPQ * 4
DOCS_OUT = ROOT / "docs" / "gpu_v02_validation"
WORK_OUT = ROOT / "artifacts" / "gpu_v02_validation_work"
PREMADE_EN = ROOT / "bdf_studio/resources/premade_voices/soulx_demo_en_prompt.mp3"
PREMADE_ZH = ROOT / "bdf_studio/resources/premade_voices/soulx_demo_zh_prompt.mp3"
STUDIO_BGM_MP3 = ROOT / "docs" / "gpu_studio_demo" / "studio_demo_bgm_192k.mp3"
STUDIO_MASTER_MP3 = ROOT / "docs" / "gpu_studio_demo" / "studio_demo_master_192k.mp3"
STUDIO_VOCAL_MP3 = ROOT / "docs" / "gpu_studio_demo" / "studio_demo_vocal_dry_192k.mp3"


def beats(*values: float) -> list[int]:
    return [int(round(value * PPQ)) for value in values]


VOCAL_CASES: dict[str, dict[str, Any]] = {
    "en": {
        "title": "v0.2 GPU score validation - English",
        "language": "en",
        "asr_language": "en",
        "reference": PREMADE_EN,
        "bpm": 96.0,
        "expected_text": "We chase the morning light through open skies",
        "notes": [
            (0, 2, 60, "We"),
            (2, 2, 62, "chase"),
            (4, 1, 64, "the"),
            (5, 3, 65, "morning"),
            (8, 4, 67, "light"),
            (12, 2, 64, "through"),
            (14, 2, 62, "open"),
            (16, 4, 60, "skies"),
        ],
    },
    "yue": {
        "title": "v0.2 GPU score validation - Cantonese",
        "language": "yue",
        "asr_language": "yue",
        "reference": PREMADE_ZH,
        "bpm": 92.0,
        "expected_text": "今夜星光輕輕照亮海港",
        "notes": [
            (0, 1, 60, "今"),
            (1, 1, 62, "夜"),
            (2, 2, 64, "星"),
            (4, 2, 67, "光"),
            (6, 1, 65, "輕"),
            (7, 1, 64, "輕"),
            (8, 2, 62, "照"),
            (10, 3, 60, "亮"),
            (13, 2, 60, "-"),
            (15, 2, 62, "海"),
            (17, 3, 60, "港"),
        ],
    },
    "mixed": {
        "title": "v0.2 GPU score validation - Mandarin English mixed",
        "language": "mixed",
        "asr_language": "auto",
        "reference": PREMADE_ZH,
        "bpm": 100.0,
        "expected_text": "我们迎着晨光 sing for the light",
        "notes": [
            (0, 1, 60, "我"),
            (1, 1, 62, "们"),
            (2, 1, 64, "迎"),
            (3, 1, 65, "着"),
            (4, 2, 67, "晨"),
            (6, 3, 69, "光"),
            (9, 3, 67, "sing"),
            (12, 2, 65, "for"),
            (14, 1, 64, "the"),
            (15, 5, 62, "light"),
        ],
    },
}


def reject_fixture_mode() -> None:
    fixture_mode = (os.environ.get("BDF_STUDIO_CI_SYNTH_FIXTURE") or os.environ.get("OPENACE_CI_SYNTH_FIXTURE"))
    os.environ.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)
    os.environ.pop("OPENACE_CI_SYNTH_FIXTURE", None)
    if fixture_mode == "1":
        raise RuntimeError("fixture mode is forbidden for real GPU v0.2 validation")


def build_vocal_project(project_id: str, case: dict[str, Any]) -> Project:
    clip_start = PPQ
    phrase_ticks = 20 * PPQ
    project = Project(
        id=project_id,
        title=str(case["title"]),
        bpm=float(case["bpm"]),
        tempo_map=[TempoPoint(ticks=0, bpm=float(case["bpm"]))],
    )
    track = Track(
        name="SoulX score validation vocal",
        type=TrackType.VOCAL,
        language=str(case["language"]),
        reference_voice_path=str(case["reference"]),
        vocal_control_mode="auto",
        unison_enabled=False,
        volume=0.9,
    )
    clip = VocalClip(name="12-20s score validation phrase", start_ticks=clip_start, duration_ticks=phrase_ticks)
    track.vocal_clips.append(clip)
    for start_beats, duration_beats, pitch, lyric in case["notes"]:
        track.notes.append(
            Note(
                start_ticks=clip_start + int(round(start_beats * PPQ)),
                duration_ticks=int(round(duration_beats * PPQ)),
                pitch=pitch,
                lyric=lyric,
                clip_id=clip.id,
            )
        )
    track.notes.sort(key=lambda note: (note.start_ticks, note.pitch))
    project.tracks.append(track)
    return project


def normalized_units(text: str, language: str) -> list[str]:
    if language == "en":
        return re.findall(r"[a-z']+", text.lower())
    if language == "yue":
        return re.findall(r"[\u3400-\u9fff\uf900-\ufaff]", text)
    cjk = re.findall(r"[\u3400-\u9fff\uf900-\ufaff]", text)
    english = re.findall(r"[a-z']+", text.lower())
    return cjk + english


def transcript_units(text: str, language: str) -> list[str]:
    return normalized_units(text, language)


def hit_rate(expected: str, transcript: str, language: str) -> dict[str, Any]:
    expected_units = normalized_units(expected, language)
    transcript_counter = Counter(transcript_units(transcript, language))
    remaining = dict(transcript_counter)
    hits = 0
    for unit in expected_units:
        if remaining.get(unit, 0) > 0:
            hits += 1
            remaining[unit] -= 1
    rate = hits / len(expected_units) if expected_units else 0.0
    return {
        "hits": hits,
        "total": len(expected_units),
        "hit_rate": round(rate, 3),
        "expected_units": expected_units,
    }


def asr_evidence(path: Path, expected: str, language: str, requested_language: str) -> dict[str, Any]:
    os.environ.setdefault("BDF_STUDIO_WHISPER_MODEL", "medium")
    model_name = os.environ["BDF_STUDIO_WHISPER_MODEL"]
    attempts: list[dict[str, Any]] = []
    for language_attempt in [requested_language, "auto"] if requested_language != "auto" else ["auto"]:
        try:
            words, detected = transcribe_lyric_words(path, language_attempt)
            transcript = " ".join(str(word.get("text", "")) for word in words).strip()
            scores = hit_rate(expected, transcript, language)
            return {
                "ok": True,
                "requested_language": requested_language,
                "used_language": language_attempt,
                "detected_language": detected,
                "model": model_name,
                "transcript": transcript,
                **scores,
            }
        except Exception as exc:
            attempts.append({"language": language_attempt, "error": repr(exc)})
    return {
        "ok": False,
        "requested_language": requested_language,
        "model": model_name,
        "errors": attempts,
        "hits": 0,
        "total": len(normalized_units(expected, language)),
        "hit_rate": 0.0,
    }


def silence_metrics(path: Path, project: Project, track: Track) -> dict[str, Any]:
    data, sample_rate = longform.mono(path)
    if not len(data):
        return {"longest_internal_low_energy_s": None, "low_energy_threshold_db": -50.0}
    first_start = min(project.ticks_to_seconds(note.start_ticks) for note in track.notes)
    last_end = max(project.ticks_to_seconds(note.end_ticks) for note in track.notes)
    start = max(0, int(first_start * sample_rate))
    end = min(len(data), int(last_end * sample_rate))
    window = max(1, int(0.1 * sample_rate))
    longest = 0
    current = 0
    for offset in range(start, max(start, end - window + 1), window):
        segment = data[offset:offset + window]
        rms = float(np.sqrt(np.mean(np.square(segment)))) if len(segment) else 0.0
        if 20.0 * np.log10(max(rms, 1e-9)) < -50.0:
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return {
        "longest_internal_low_energy_s": round(longest * 0.1, 2),
        "low_energy_threshold_db": -50.0,
        "analysis_start_s": round(first_start, 3),
        "analysis_end_s": round(last_end, 3),
    }


def encode_and_metrics(source: Path, output_name: str) -> dict[str, Any]:
    target = DOCS_OUT / output_name
    longform.encode_mp3(source, target)
    metrics = longform.multichannel_metrics(source)
    loudness = longform._ffmpeg_loudness_measurement(source)
    return {
        "mp3": output_name,
        **metrics,
        "ffmpeg_loudness": loudness,
    }


def validate_vocal_case(base: str, key: str, case: dict[str, Any]) -> dict[str, Any]:
    project_id = longform.create_project(base, str(case["title"]))
    project = build_vocal_project(project_id, case)
    longform.put_project(base, project)
    track = project.tracks[0]
    job = longform.submit_and_wait(
        base,
        project_id,
        "vocal",
        {"track_id": track.id},
        f"{key} real SoulX score validation",
        7200,
    )
    output_path = Path(str(job.get("output_path") or ""))
    if not output_path.exists():
        raise RuntimeError(f"{key} vocal render missing: {output_path}")
    resolved_mode = resolve_soulx_control_mode(track)
    times, f0 = extract_f0(output_path)
    acoustic = rendered_vocal_acoustic_metrics(
        project,
        track.notes,
        times,
        f0,
        pitch_automation=track.active_vocal_automation().pitch_cents,
    )
    evidence = encode_and_metrics(output_path, f"{key}_score_dry_192k.mp3")
    asr = asr_evidence(output_path, str(case["expected_text"]), str(case["language"]), str(case["asr_language"]))
    silence = silence_metrics(output_path, project, track)
    failures = longform.metric_failures(evidence)
    if resolved_mode != "score":
        failures.append(f"resolved_control_mode={resolved_mode}, expected score")
    if not 12.0 <= float(evidence["duration_s"]) <= 20.0:
        failures.append(f"duration {evidence['duration_s']} outside 12-20s")
    pitch_median = acoustic.get("pitch", {}).get("median_abs_error_cents")
    if pitch_median is None or float(pitch_median) > 45.0:
        failures.append(f"F0 median pitch error {pitch_median} >45 cents/unmeasured")
    if float(evidence["peak"]) >= 0.995:
        failures.append(f"sample peak {evidence['peak']} indicates severe clipping")
    internal_low = silence.get("longest_internal_low_energy_s")
    if internal_low is not None and float(internal_low) > 1.0:
        failures.append(f"internal low-energy gap {internal_low}s inside sung phrase")
    return {
        "project_id": project_id,
        "job_id": job["id"],
        "job_message": job.get("message"),
        "reference_voice": str(case["reference"]),
        "language": case["language"],
        "expected_text": case["expected_text"],
        "resolved_control_mode": resolved_mode,
        "duration_s": evidence["duration_s"],
        "audio": evidence,
        "f0_acoustic": acoustic,
        "asr": asr,
        "silence": silence,
        "ok": not failures,
        "failures": failures,
    }


def _extract_audio_excerpt(source_mp3: Path, output: Path, start_s: float, duration_s: float, label: str) -> Path:
    if not source_mp3.exists():
        raise RuntimeError(f"{label} source missing: {source_mp3}; run scripts/render_gpu_studio_demo.py first")
    output.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{start_s:.3f}", "-t", f"{duration_s:.3f}", "-i", str(source_mp3),
        "-acodec", "pcm_s24le", str(output),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if result.returncode != 0 or not output.exists():
        raise RuntimeError(f"failed to prepare {label} excerpt: {result.stderr[-800:]}")
    return output


def make_music_excerpt(work: Path) -> Path:
    return _extract_audio_excerpt(STUDIO_BGM_MP3, work / "ace_validation_source_18s.wav", 28.0, 18.0, "studio-demo BGM")


def make_repaint_excerpt(work: Path) -> Path:
    source = STUDIO_MASTER_MP3 if STUDIO_MASTER_MP3.exists() else STUDIO_BGM_MP3
    return _extract_audio_excerpt(source, work / "ace_repaint_source_18s.wav", 27.0, 18.0, "studio-demo master")


def make_complete_excerpt(work: Path) -> Path:
    return _extract_audio_excerpt(STUDIO_VOCAL_MP3, work / "ace_complete_vocal_source_18s.wav", 24.0, 18.0, "studio-demo dry vocal")


def repaint_interior_metrics(before: Path, after: Path, start_s: float, end_s: float) -> dict[str, Any]:
    before_data, before_sr = longform.mono(before)
    after_data, after_sr = longform.mono(after)
    pad = min(0.25, max(0.0, (end_s - start_s) * 0.2))
    s0, s1 = start_s + pad, end_s - pad
    before_seg = before_data[max(0, int(round(s0 * before_sr))):min(len(before_data), int(round(s1 * before_sr)))]
    after_seg = after_data[max(0, int(round(s0 * after_sr))):min(len(after_data), int(round(s1 * after_sr)))]
    before_rms = float(np.sqrt(np.mean(np.square(before_seg)))) if len(before_seg) else 0.0
    after_rms = float(np.sqrt(np.mean(np.square(after_seg)))) if len(after_seg) else 0.0
    after_peak = float(np.max(np.abs(after_seg))) if len(after_seg) else 0.0
    before_rms_db = round(float(20.0 * np.log10(max(before_rms, 1e-9))), 2)
    after_rms_db = round(float(20.0 * np.log10(max(after_rms, 1e-9))), 2)
    rms_ratio = round(after_rms / max(before_rms, 1e-9), 4)
    ok = bool(len(before_seg) and len(after_seg) and after_rms_db >= -35.0 and rms_ratio >= 0.20)
    return {
        "range_s": [round(s0, 3), round(s1, 3)],
        "before_rms_db": before_rms_db,
        "after_rms_db": after_rms_db,
        "after_peak": round(after_peak, 5),
        "rms_ratio": rms_ratio,
        "ok": ok,
    }


def create_audio_project(base: str, title: str, source: Path) -> tuple[str, Project, AudioClip]:
    project_id = longform.create_project(base, title)
    info = sf.info(str(source))
    duration_s = float(info.frames) / float(info.samplerate)
    project = Project(id=project_id, title=title, bpm=120.0, tempo_map=[TempoPoint(ticks=0, bpm=120.0)])
    duration_ticks = project.seconds_to_ticks(duration_s)
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=duration_ticks, label="Real ACE-Step BGM excerpt")
    track = Track(name="Real music source", type=TrackType.AUDIO, clips=[clip], volume=0.9)
    project.tracks.append(track)
    longform.put_project(base, project)
    return project_id, project, clip


def boundary_step_metrics(before: Path, after: Path, times_s: list[float]) -> dict[str, Any]:
    seams = longform.seam_metrics(after, times_s)
    before_data, before_sr = longform.mono(before)
    after_data, after_sr = longform.mono(after)
    duration_delta = abs(len(after_data) / after_sr - len(before_data) / before_sr) if before_sr and after_sr else None
    return {**seams, "duration_delta_s": round(duration_delta, 5) if duration_delta is not None else None}


def validate_repaint(base: str, source: Path) -> dict[str, Any]:
    project_id, project, clip = create_audio_project(base, "v0.2 GPU ACE-Step repaint validation", source)
    start_s, end_s = 5.0, 10.0
    target_lyrics = "就算黑夜偶尔太长"
    job = longform.submit_and_wait(
        base,
        project_id,
        "repaint",
        {
            "clip_id": clip.id,
            "source_audio": str(source),
            "start_s": start_s,
            "end_s": end_s,
            "caption": "seamless warm mandarin pop repaint with natural boundary transitions",
            "lyrics": target_lyrics,
            "repaint_strength": 0.55,
        },
        "ACE-Step repaint physical validation",
        10800,
    )
    output = Path(str(job.get("output_path") or ""))
    if not output.exists():
        raise RuntimeError(f"repaint output missing: {output}")
    after_metrics = encode_and_metrics(output, "repaint_after_192k.mp3")
    before_metrics = encode_and_metrics(source, "repaint_before_192k.mp3")
    boundaries = boundary_step_metrics(source, output, [start_s, end_s])
    interior = repaint_interior_metrics(source, output, start_s, end_s)
    final_project = longform.fetch_project(base, project_id)
    updated_clip = next((item for track in final_project["tracks"] for item in track.get("clips", []) if item["id"] == clip.id), None)
    failures = longform.metric_failures(after_metrics)
    if not interior["ok"]:
        failures.append(
            f"repaint interior collapsed: after_rms_db={interior['after_rms_db']}, rms_ratio={interior['rms_ratio']}"
        )
    if not boundaries["ok"]:
        failures.append("repaint boundary max_sample_step exceeds seamless threshold")
    if boundaries["duration_delta_s"] is None or float(boundaries["duration_delta_s"]) > 0.02:
        failures.append(f"repaint duration delta {boundaries['duration_delta_s']} exceeds 20ms")
    if updated_clip is None or updated_clip.get("path") != str(output) or updated_clip.get("updated_by_job_id") != job["id"]:
        failures.append("repaint output was not atomically integrated into the source arrangement clip")
    return {
        "project_id": project_id,
        "job_id": job["id"],
        "range_s": [start_s, end_s],
        "lyrics": target_lyrics,
        "before": before_metrics,
        "after": after_metrics,
        "boundaries": boundaries,
        "interior": interior,
        "integration": {"clip_id": clip.id, "updated_clip_path": updated_clip.get("path") if updated_clip else None},
        "ok": not failures,
        "failures": failures,
    }


def validate_complete(base: str, source: Path) -> dict[str, Any]:
    project_id = longform.create_project(base, "v0.2 GPU ACE-Step complete validation")
    job = longform.submit_and_wait(
        base,
        project_id,
        "vocal2bgm",
        {
            "source_audio": str(source),
            "caption": "clean warm mandarin pop accompaniment with controlled low end, natural drums, bass and keyboard",
            "music_track_classes": ["drums", "bass", "keyboard"],
        },
        "ACE-Step complete vocal2bgm physical validation",
        10800,
    )
    output = Path(str(job.get("output_path") or ""))
    if not output.exists():
        raise RuntimeError(f"complete output missing: {output}")
    source_metrics = encode_and_metrics(source, "complete_vocal_source_192k.mp3")
    output_metrics = encode_and_metrics(output, "complete_bgm_192k.mp3")
    failures = longform.metric_failures(output_metrics)
    duration_s = float(output_metrics["duration_s"])
    if not 15.0 <= duration_s <= 20.0:
        failures.append(f"complete duration {duration_s} outside 15-20s smoke target")
    if float(output_metrics.get("sub20hz_energy_ratio", 0.0)) > 0.008:
        failures.append(
            f"complete sub20hz_energy_ratio {output_metrics['sub20hz_energy_ratio']} exceeds 0.008 (corrupted/rumble artifact)"
        )
    if float(output_metrics["ac_rms"]) < 0.01:
        failures.append("complete accompaniment output is too quiet/DC-like")
    final_project = longform.fetch_project(base, project_id)
    rows = [
        item
        for track in final_project["tracks"]
        for item in track.get("clips", [])
        if item.get("created_by_job_id") == job["id"]
    ]
    if not rows:
        failures.append("complete output clip missing from arrangement")
    return {
        "project_id": project_id,
        "job_id": job["id"],
        "source": source_metrics,
        "output": output_metrics,
        "runner_contract": {
            "task_type": "complete",
            "model": "acestep-v15-base",
            "inference_steps": default_inference_steps_for_task("complete"),
            "guidance_scale": default_guidance_scale_for_task("complete"),
            "dcw_enabled": default_dcw_enabled_for_task("complete"),
            "shift": default_shift_for_task("complete"),
        },
        "arrangement_clip": rows[0] if rows else None,
        "ok": not failures,
        "failures": failures,
    }


def validate_instrument_layer(base: str, source: Path) -> dict[str, Any]:
    project_id, project, clip = create_audio_project(base, "v0.2 GPU ACE-Step instrument-layer validation", source)
    start_s, end_s = 3.0, 15.0
    before_master_work = WORK_OUT / "lego_before_total_mix.wav"
    longform.http_download(f"{base}/api/projects/{project_id}/export/wav", before_master_work, timeout=1200)
    before_mix_metrics = encode_and_metrics(before_master_work, "lego_before_total_mix_192k.mp3")
    job = longform.submit_and_wait(
        base,
        project_id,
        "instrument-layer",
        {
            "clip_id": clip.id,
            "source_audio": str(source),
            "start_s": start_s,
            "end_s": end_s,
            "music_track": "strings",
            "caption": "warm legato string ensemble layer matching the pop ballad harmony",
        },
        "ACE-Step lego strings physical validation",
        10800,
    )
    output = Path(str(job.get("output_path") or ""))
    if not output.exists():
        raise RuntimeError(f"instrument-layer output missing: {output}")
    layer_metrics = encode_and_metrics(output, "lego_strings_layer_192k.mp3")
    final_project = longform.fetch_project(base, project_id)
    layer_rows = [
        (track, item)
        for track in final_project["tracks"]
        for item in track.get("clips", [])
        if item.get("created_by_job_id") == job["id"]
    ]
    expected_start_ticks = project.seconds_to_ticks(start_s)
    master_work = WORK_OUT / "lego_total_mix.wav"
    longform.http_download(f"{base}/api/projects/{project_id}/export/wav", master_work, timeout=1200)
    mix_metrics = encode_and_metrics(master_work, "lego_total_mix_192k.mp3")
    failures = longform.metric_failures(layer_metrics)
    if float(layer_metrics.get("sub20hz_energy_ratio", 0.0)) > 0.008:
        failures.append(
            f"lego layer sub20hz_energy_ratio {layer_metrics['sub20hz_energy_ratio']} exceeds 0.008 (corrupted/rumble artifact)"
        )
    if not layer_rows:
        failures.append("lego layer clip missing from arrangement")
    else:
        _track, row = layer_rows[0]
        tick_error = abs(int(row.get("start_ticks", -10**9)) - int(expected_start_ticks)
        )
        duration_s = float(layer_metrics["duration_s"])
        if tick_error > 2:
            failures.append(f"lego layer start misplaced by {tick_error} ticks")
        if abs(duration_s - (end_s - start_s)) > 0.05:
            failures.append(f"lego layer duration {duration_s} does not match 12s selection")
    failures.extend("total mix " + item for item in longform.metric_failures(mix_metrics))
    return {
        "project_id": project_id,
        "job_id": job["id"],
        "selection_s": [start_s, end_s],
        "music_track": "strings",
        "layer": layer_metrics,
        "before_total_mix": before_mix_metrics,
        "total_mix": mix_metrics,
        "arrangement_clip": layer_rows[0][1] if layer_rows else None,
        "expected_start_ticks": expected_start_ticks,
        "ok": not failures,
        "failures": failures,
    }


def validate_music_enhance(base: str, source: Path) -> dict[str, Any]:
    project_id, _project, _clip = create_audio_project(base, "v0.2 GPU ACE-Step music-enhancer validation", source)
    start_s, end_s = 2.0, 14.0
    job = longform.submit_and_wait(
        base,
        project_id,
        "music-enhance",
        {
            "start_s": start_s,
            "end_s": end_s,
            "caption": "enhance into a polished warm studio pop ballad with clear strings and controlled dynamics",
            "cover_strength": 0.65,
        },
        "ACE-Step music enhancer physical validation",
        10800,
    )
    output = Path(str(job.get("output_path") or ""))
    input_mixture = Path(str(job.get("source_audio") or ""))
    if not output.exists():
        raise RuntimeError(f"music enhancer output missing: {output}")
    if not input_mixture.exists():
        raise RuntimeError(f"music enhancer input mixture missing: {input_mixture}")
    before_metrics = encode_and_metrics(input_mixture, "music_enhance_before_192k.mp3")
    after_metrics = encode_and_metrics(output, "music_enhance_after_192k.mp3")
    failures = longform.metric_failures(after_metrics)
    duration_delta = abs(float(after_metrics["duration_s"]) - float(before_metrics["duration_s"]))
    if duration_delta > 0.05:
        failures.append(f"music enhancer duration delta {duration_delta:.4f}s exceeds 50ms")
    if float(after_metrics["ffmpeg_loudness"]["input_tp"]) >= -0.3:
        failures.append(f"music enhancer true peak {after_metrics['ffmpeg_loudness']['input_tp']} too hot")
    if float(after_metrics["ac_rms"]) < 0.01:
        failures.append("music enhancer output is too quiet/DC-like")
    final_project = longform.fetch_project(base, project_id)
    rows = [
        item
        for track in final_project["tracks"]
        for item in track.get("clips", [])
        if item.get("created_by_job_id") == job["id"]
    ]
    if not rows:
        failures.append("music enhancer output clip missing from arrangement")
    return {
        "project_id": project_id,
        "job_id": job["id"],
        "selection_s": [start_s, end_s],
        "before": before_metrics,
        "after": after_metrics,
        "duration_delta_s": round(duration_delta, 5),
        "arrangement_clip": rows[0] if rows else None,
        "ok": not failures,
        "failures": failures,
    }


def write_report(report: dict[str, Any]) -> None:
    DOCS_OUT.mkdir(parents=True, exist_ok=True)
    lines = [
        "# OpenACE v0.2.0 真 NVIDIA T4 GPU 验收矩阵报告",
        "",
        f"- GPU：`{report.get('gpu', {}).get('name', 'unknown')}`，显存 `{report.get('gpu', {}).get('memory_total', 'unknown')}`，驱动 `{report.get('gpu', {}).get('driver_version', 'unknown')}`",
        f"- 结论：`{'PASS' if report.get('ok') else 'FAIL'}`",
        "- 全程未设置 `OPENACE_CI_SYNTH_FIXTURE`；所有音频均由物理 GPU 上的真实 SoulX/ACE-Step 推理产生。",
        "- 所有 `_192k.mp3` 证据文件在封装后强制 ffprobe 复验为 48 kHz stereo / 192 kbps；客观 DSP/F0 指标仍直接来自原始 WAV。",
        "",
        "## 多语种 `--control score` 干声样本",
        "",
        "| 语种 | resolved mode | 时长(s) | F0 median(cents) | ASR hit rate | 试听 | 结果 |",
        "|---|---|---:|---:|---:|---|---|",
    ]
    for key, row in report.get("vocal_matrix", {}).items():
        lines.append(
            f"| {key} | {row.get('resolved_control_mode')} | {row.get('duration_s')} | "
            f"{row.get('f0_acoustic', {}).get('pitch', {}).get('median_abs_error_cents')} | "
            f"{row.get('asr', {}).get('hit_rate')} | `{row.get('audio', {}).get('mp3')}` | "
            f"{'PASS' if row.get('ok') else 'FAIL'} |"
        )
    lines.extend([
        "",
        "## ACE-Step 物理卡链路",
        "",
        "| 链路 | 时长/范围 | 边界或时长指标 | 试听 | 结果 |",
        "|---|---|---:|---|---|",
    ])
    repaint = report.get("acestep", {}).get("repaint", {})
    if repaint:
        interior = repaint.get("interior", {})
        lines.append(
            f"| repaint | {repaint.get('range_s')} | worst step {repaint.get('boundaries', {}).get('worst_max_sample_step')}, "
            f"interior RMS {interior.get('after_rms_db')} dB (ratio {interior.get('rms_ratio')}), "
            f"duration delta {repaint.get('boundaries', {}).get('duration_delta_s')}s | "
            f"`repaint_before_192k.mp3` / `repaint_after_192k.mp3` | {'PASS' if repaint.get('ok') else 'FAIL'} |"
        )
    complete = report.get("acestep", {}).get("complete", {})
    if complete:
        runner = complete.get("runner_contract", {})
        lines.append(
            f"| complete vocal2bgm | 18s dry-vocal excerpt | duration {complete.get('output', {}).get('duration_s')}s, "
            f"sub20Hz {complete.get('output', {}).get('sub20hz_energy_ratio')}, "
            f"TP {complete.get('output', {}).get('ffmpeg_loudness', {}).get('input_tp')}dBTP, "
            f"base {runner.get('inference_steps')} steps/guidance {runner.get('guidance_scale')}/DCW {runner.get('dcw_enabled')}/shift {runner.get('shift')} | "
            f"`complete_vocal_source_192k.mp3` / `complete_bgm_192k.mp3` | {'PASS' if complete.get('ok') else 'FAIL'} |"
        )
    lego = report.get("acestep", {}).get("instrument_layer", {})
    if lego:
        lines.append(
            f"| lego strings | {lego.get('selection_s')} | layer duration {lego.get('layer', {}).get('duration_s')}s, "
            f"sub20Hz {lego.get('layer', {}).get('sub20hz_energy_ratio')}, "
            f"TP {lego.get('layer', {}).get('ffmpeg_loudness', {}).get('input_tp')}dBTP | "
            f"`lego_before_total_mix_192k.mp3` / `lego_total_mix_192k.mp3`, layer `lego_strings_layer_192k.mp3` | {'PASS' if lego.get('ok') else 'FAIL'} |"
        )
    enhance = report.get("acestep", {}).get("music_enhance", {})
    if enhance:
        lines.append(
            f"| music enhancer | {enhance.get('selection_s')} | duration delta {enhance.get('duration_delta_s')}s, "
            f"TP {enhance.get('after', {}).get('ffmpeg_loudness', {}).get('input_tp')}dBTP | "
            f"`music_enhance_before_192k.mp3` / `music_enhance_after_192k.mp3` | {'PASS' if enhance.get('ok') else 'FAIL'} |"
        )
    lines.extend([
        "",
        "## 客观数据与排障入口",
        "",
        "- `report.json`：完整机器可读指标、job id、ASR transcript、DSP/响度数据与失败列表。",
        "- `repaint`/`lego` 硬门禁通过时不会触发 shift/track A/B 排障；音乐性与其他随机种子/乐器层稳定性仍以人工听音为准。",
        "- ASR hit rate 是可复现的机器听辨线索而不是硬门禁；尤其混合语种样本仍需结合 `192k` MP3 人工确认歌词清晰度。",
        "- 干声样本：`en_score_dry_192k.mp3`、`yue_score_dry_192k.mp3`、`mixed_score_dry_192k.mp3`。",
        "- ACE-Step 对比样本：`repaint_before/after`、`complete_vocal_source/complete_bgm`、`lego_before_total_mix/lego_total_mix`（另附独立 `lego_strings_layer`）、`music_enhance_before/after`。",
        "",
    ])
    failures = report.get("failures") or []
    if failures:
        lines.extend(["## 失败项", ""] + [f"- {item}" for item in failures] + [""])
    (DOCS_OUT / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8893)
    parser.add_argument("--keep-work", action="store_true")
    parser.add_argument("--skip-vocal", action="store_true")
    parser.add_argument("--skip-acestep", action="store_true")
    args = parser.parse_args()
    reject_fixture_mode()
    WORK_OUT.mkdir(parents=True, exist_ok=True)
    DOCS_OUT.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "fixture_mode": False,
        "gpu": longform.nvidia_gpu_info(),
        "vocal_matrix": {},
        "acestep": {},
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

        if not args.skip_vocal:
            for key, case in VOCAL_CASES.items():
                try:
                    row = validate_vocal_case(base, key, case)
                except Exception as exc:
                    row = {"ok": False, "failures": [repr(exc)], "error": repr(exc), "language": case["language"]}
                report["vocal_matrix"][key] = row
                report["failures"].extend(f"{key}: {item}" for item in row.get("failures", []))

        if not args.skip_acestep:
            repaint_source = make_repaint_excerpt(WORK_OUT)
            complete_source = make_complete_excerpt(WORK_OUT)
            bgm_source = make_music_excerpt(WORK_OUT)
            for key, source_path, validator in (
                ("repaint", repaint_source, validate_repaint),
                ("complete", complete_source, validate_complete),
                ("instrument_layer", bgm_source, validate_instrument_layer),
                ("music_enhance", bgm_source, validate_music_enhance),
            ):
                try:
                    row = validator(base, source_path)
                except Exception as exc:
                    row = {"ok": False, "failures": [repr(exc)], "error": repr(exc)}
                report["acestep"][key] = row
                report["failures"].extend(f"{key}: {item}" for item in row.get("failures", []))

        report["ok"] = not report["failures"]
        report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        (DOCS_OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        write_report(report)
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

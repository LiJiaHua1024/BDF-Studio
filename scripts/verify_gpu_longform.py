#!/usr/bin/env python3
"""Real-GPU 60-120s longform acceptance for OpenACE.

The script never enables OPENACE_CI_SYNTH_FIXTURE. It drives the production HTTP
server and queued worker, renders a multi-section Mandarin song on CUDA, exports
master/stems/karaoke video, audits GPU memory across repeated SVS+ACE-Step+Demucs
render loops, and writes a Git-archivable evidence package under
docs/gpu_verification_longform/.
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bdf_studio.core.audio import read_audio  # noqa: E402
from bdf_studio.core.diagnostics import (  # noqa: E402
    extract_f0,
    rendered_vocal_acoustic_metrics,
    write_acoustic_metrics,
    write_diagnostic,
)
from bdf_studio.core.models import (  # noqa: E402
    Breath,
    EffectInstance,
    EnvelopePoint,
    MidiClip,
    MidiControlPoint,
    MidiNote,
    Note,
    Project,
    ReverbSettings,
    TempoPoint,
    Track,
    TrackType,
    UnisonVoice,
    Vibrato,
    VocalClip,
)
from bdf_studio.core.platform_utils import utf8_subprocess_env  # noqa: E402
from bdf_studio.exporters.master import _ffmpeg_loudness_measurement  # noqa: E402
from bdf_studio.importers.audio import transcribe_lyric_words  # noqa: E402

PPQ = 480
BAR = PPQ * 4
CLIP_BARS = 8
CLIP_TICKS = BAR * CLIP_BARS
SONG_TICKS = CLIP_TICKS * 3
REFERENCE_ZH = ROOT / "external/SoulX-Singer/example/audio/zh_prompt.mp3"
DOCS_OUT = ROOT / "docs" / "gpu_verification_longform"
WORK_OUT = ROOT / "artifacts" / "gpu_longform_work"

DURS_LYRIC = (240, 240, 480, 480, 480, 480, 480, 720)
DURS_BREATHE = (240, 240, 480, 480, 480, 240, 240, 960)
DURS_SOAR = (240, 240, 480, 480, 480, 480, 240, 960)

# 12 two-bar C-major Mandopop ballad phrases (24 bars total, 8 syllables per phrase).
MELODY_PHRASES: list[tuple[str, tuple[int, ...], tuple[int, ...]]] = [
    ("夜色轻轻落满窗台", (60, 62, 64, 67, 67, 64, 62, 62), DURS_LYRIC),
    ("微光照亮沉默人海", (64, 67, 69, 69, 67, 64, 62, 64), DURS_LYRIC),
    ("你把心事折成纸船", (65, 67, 69, 67, 65, 64, 62, 64), DURS_LYRIC),
    ("晚风吹过江岸漂来", (62, 64, 65, 64, 62, 60, 62, 67), DURS_BREATHE),
    ("星光落在无声肩头", (67, 69, 72, 72, 69, 67, 64, 67), DURS_SOAR),
    ("我们把梦唱成暖流", (69, 72, 74, 72, 69, 67, 64, 67), DURS_SOAR),
    ("就算黑夜漫长难走", (65, 67, 69, 72, 69, 67, 64, 64), DURS_SOAR),
    ("这首歌陪你到最后", (62, 64, 65, 69, 67, 64, 62, 62), DURS_BREATHE),
    ("穿云越海依然炙热", (69, 67, 65, 69, 67, 64, 62, 67), DURS_LYRIC),
    ("你的名字如此清澈", (64, 67, 71, 69, 67, 64, 67, 69), DURS_LYRIC),
    ("所有星辰为你闪烁", (69, 72, 74, 72, 69, 67, 64, 67), DURS_SOAR),
    ("微光终会照亮银河", (64, 67, 67, 65, 62, 64, 62, 60), DURS_SOAR),
]
LYRIC_PHRASES = [phrase for phrase, _, _ in MELODY_PHRASES]
LYRICS = "".join(LYRIC_PHRASES)


def http_json(method: str, url: str, payload: dict[str, Any] | None = None, timeout: int = 60) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def http_download(url: str, output: Path, timeout: int = 600) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=timeout) as response, output.open("wb") as handle:
        shutil.copyfileobj(response, handle)
    return output


def wait_health(base: str, timeout_s: int = 90) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            health = http_json("GET", f"{base}/api/health", timeout=3)
            if health.get("ok"):
                return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("OpenACE HTTP server did not become healthy")


def wait_job(base: str, job_id: str, timeout_s: int = 7200, label: str = "job") -> dict[str, Any]:
    deadline = time.time() + timeout_s
    last_progress = -1.0
    last_message = ""
    while time.time() < deadline:
        try:
            job = http_json("GET", f"{base}/api/jobs/{job_id}", timeout=30)
        except (TimeoutError, urllib.error.URLError) as exc:
            # Long real-model post-processing can monopolize a small host for tens of
            # seconds. A polling timeout is transient while the overall job deadline remains.
            reason = str(getattr(exc, "reason", exc)).lower()
            if "timed out" not in reason and not isinstance(exc, TimeoutError):
                raise
            time.sleep(2.0)
            continue
        status = job.get("status")
        progress = float(job.get("progress") or 0.0)
        message = str(job.get("message") or "")
        if abs(progress - last_progress) >= 0.08 or message != last_message:
            print(json.dumps({"job": label, "status": status, "progress": round(progress, 3), "message": message}, ensure_ascii=False), flush=True)
            last_progress = progress
            last_message = message
        if status == "completed":
            return job
        if status in {"failed", "canceled"}:
            raise RuntimeError(f"{label} {job_id} {status}: {job.get('error') or message}")
        time.sleep(2.0)
    raise TimeoutError(f"{label} {job_id} did not finish")


def submit_and_wait(base: str, project_id: str, endpoint: str, payload: dict[str, Any], label: str, timeout_s: int = 7200) -> dict[str, Any]:
    job = http_json("POST", f"{base}/api/projects/{project_id}/render/{endpoint}", payload, timeout=60)
    finished = wait_job(base, job["id"], timeout_s, label)
    return finished


def nvidia_memory_mib() -> int | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    try:
        return int(result.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        return None


def nvidia_gpu_info() -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": repr(exc)}
    if result.returncode != 0:
        return {"error": result.stderr.strip()}
    name, total, driver = [item.strip() for item in result.stdout.strip().split(",", 2)]
    return {"name": name, "memory_total": total, "driver_version": driver, "initial_memory_used_mib": nvidia_memory_mib()}


def torch_memory_snapshot(torch_module) -> dict[str, int | None]:
    if torch_module is None or not torch_module.cuda.is_available():
        return {"memory_allocated_bytes": None, "max_memory_allocated_bytes": None}
    return {
        "memory_allocated_bytes": int(torch_module.cuda.memory_allocated()),
        "max_memory_allocated_bytes": int(torch_module.cuda.max_memory_allocated()),
    }


class GpuMemoryAudit:
    """Sample cross-process nvidia-smi memory while one complete render loop runs."""

    def __init__(self, torch_module):
        self.torch = torch_module
        self.samples: list[int] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _poll(self) -> None:
        while not self._stop.is_set():
            value = nvidia_memory_mib()
            if value is not None:
                self.samples.append(value)
            self._stop.wait(0.5)

    def snapshot(self) -> dict[str, Any]:
        return {**torch_memory_snapshot(self.torch), "nvidia_smi_memory_used_mib": nvidia_memory_mib()}

    def start(self) -> dict[str, Any]:
        if self.torch is not None and self.torch.cuda.is_available():
            self.torch.cuda.reset_peak_memory_stats()
        before = self.snapshot()
        self.samples = []
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll, daemon=True)
        self._thread.start()
        return before

    def finish(self) -> dict[str, Any]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        gc.collect()
        if self.torch is not None and self.torch.cuda.is_available():
            self.torch.cuda.empty_cache()
        time.sleep(3.0)
        value = nvidia_memory_mib()
        if value is not None:
            self.samples.append(value)
        cleanup = self.snapshot()
        return {
            "peak": {
                **torch_memory_snapshot(self.torch),
                "nvidia_smi_memory_used_mib": max(self.samples) if self.samples else None,
            },
            "cleanup": cleanup,
            "sample_count": len(self.samples),
            "samples_mib": self.samples,
        }


def mono(path: Path) -> tuple[np.ndarray, int]:
    audio, sr = read_audio(path)
    data = np.asarray(audio, dtype=np.float32)
    if data.ndim > 1:
        data = data.mean(axis=1)
    return data, sr


def multichannel_metrics(path: Path) -> dict[str, Any]:
    audio, sr = read_audio(path)
    samples = np.asarray(audio, dtype=np.float32)
    if samples.ndim == 1:
        channels = samples[:, None]
    else:
        channels = samples
    duration = len(samples) / float(sr) if sr else 0.0
    finite = bool(np.isfinite(samples).all()) if samples.size else False
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    means = np.mean(channels, axis=0) if samples.size else np.array([1.0])
    total_power = float(np.mean(np.square(channels))) if samples.size else 0.0
    dc_energy_ratio = float(np.mean(np.square(means)) / total_power) if total_power > 1e-12 else 1.0
    centered = channels - means[None, :] if samples.size else channels
    ac_rms = float(np.sqrt(np.mean(np.square(centered)))) if samples.size else 0.0
    if samples.size:
        spectrum_power = np.abs(np.fft.rfft(channels, axis=0)) ** 2
        frequencies = np.fft.rfftfreq(len(channels), d=1.0 / float(sr))
        sub20 = float(np.sum(spectrum_power[frequencies <= 20.0]))
        total = float(np.sum(spectrum_power))
        sub20_ratio = sub20 / total if total > 1e-12 else 1.0
    else:
        sub20_ratio = 1.0
    return {
        "path": str(path),
        "duration_s": round(duration, 4),
        "sample_rate": sr,
        "finite": finite,
        "peak": round(peak, 6),
        "max_abs_dc_offset": round(float(np.max(np.abs(means))) if samples.size else 1.0, 6),
        "dc_energy_ratio": round(dc_energy_ratio, 6),
        "sub20hz_energy_ratio": round(sub20_ratio, 6),
        "ac_rms": round(ac_rms, 6),
    }


def metric_failures(metrics: dict[str, Any]) -> list[str]:
    failures = []
    if not metrics["finite"]:
        failures.append("audio contains NaN/Inf")
    if metrics["max_abs_dc_offset"] > 0.05:
        failures.append("max_abs_dc_offset>0.05")
    if metrics["dc_energy_ratio"] > 0.05:
        failures.append("dc_energy_ratio>0.05")
    if metrics["sub20hz_energy_ratio"] > 0.15:
        failures.append("sub20hz_energy_ratio>0.15")
    if metrics["ac_rms"] < 0.01:
        failures.append("ac_rms<0.01")
    return failures


def make_note(start: int, duration: int, pitch: int, lyric: str, index: int) -> Note:
    kwargs: dict[str, Any] = {}
    if duration >= 720:
        kwargs["vibrato"] = Vibrato(
            start_ratio=0.32,
            depth_cents=22.0 + (index % 3) * 4.0,
            frequency_hz=4.8 + (index % 2) * 0.4,
            attack_ratio=0.25,
            release_ratio=0.20,
        )
    return Note(start_ticks=start, duration_ticks=duration, pitch=pitch, lyric=lyric, **kwargs)


def add_longform_vocal(track: Track) -> None:
    phrase_len = BAR * 2
    note_index = 0
    for phrase_idx, (phrase, pitches, durations) in enumerate(MELODY_PHRASES):
        phrase_start = phrase_idx * phrase_len
        cursor = phrase_start
        for ch, pitch, dur in zip(phrase, pitches, durations, strict=True):
            track.notes.append(make_note(cursor, dur, pitch, ch, note_index))
            cursor += dur
            note_index += 1
    for clip_index in range(3):
        start = clip_index * CLIP_TICKS
        clip = VocalClip(name=f"Longform vocal section {clip_index + 1}", start_ticks=start, duration_ticks=CLIP_TICKS)
        track.vocal_clips.append(clip)
        for note in track.notes:
            if start <= note.start_ticks < start + CLIP_TICKS:
                note.clip_id = clip.id
    for phrase_idx in (1, 2, 4, 5, 6, 8, 9, 10):
        phrase_start = phrase_idx * phrase_len
        breath_start = phrase_start - (260 if phrase_idx in (4, 8) else 210)
        track.breaths.append(
            Breath(
                start_ticks=breath_start,
                duration_ticks=180,
                intensity=0.72 if phrase_idx not in (4, 8) else 0.85,
                timbre="soft" if phrase_idx not in (4, 8) else "natural",
            )
        )
    track.automation.pitch_cents = [
        EnvelopePoint(ticks=0, value=0.0),
        EnvelopePoint(ticks=CLIP_TICKS + BAR * 2, value=8.0),
        EnvelopePoint(ticks=CLIP_TICKS * 2, value=0.0),
        EnvelopePoint(ticks=CLIP_TICKS * 2 + BAR * 4, value=10.0),
        EnvelopePoint(ticks=SONG_TICKS, value=0.0),
    ]


def make_midi_clip() -> MidiClip:
    chords = [
        # Verse 1 (Bars 0-7): C - G/B - Am7 - Em7 - Fmaj7 - C/E - Dm7 - G
        (48, 52, 55, 60),
        (47, 50, 55, 59),
        (45, 52, 55, 60),
        (40, 47, 50, 55),
        (41, 48, 52, 57),
        (40, 48, 52, 55),
        (50, 53, 57, 60),
        (43, 50, 55, 59),
        # Chorus (Bars 8-15): C - G - Am7 - Em7 - Fmaj7 - C - Dm7 - G
        (48, 52, 55, 60),
        (43, 50, 55, 59),
        (45, 52, 55, 60),
        (40, 47, 50, 55),
        (41, 48, 52, 57),
        (48, 52, 55, 60),
        (50, 53, 57, 60),
        (43, 50, 55, 59),
        # Bridge & Final Chorus (Bars 16-23): Fmaj7 - G - Em7 - Am7 - Fmaj7 - G - Dm7/G - C
        (41, 48, 52, 57),
        (43, 50, 55, 59),
        (40, 47, 50, 55),
        (45, 52, 55, 60),
        (41, 48, 52, 57),
        (43, 50, 55, 59),
        (43, 53, 57, 60),
        (48, 52, 55, 60),
    ]
    notes: list[MidiNote] = []
    control_cc1: list[MidiControlPoint] = []
    control_cc11: list[MidiControlPoint] = []
    control_cc64: list[MidiControlPoint] = []
    pitch_bend: list[MidiControlPoint] = []
    total_bars = SONG_TICKS // BAR
    for bar in range(total_bars):
        bar_start = bar * BAR
        chord = chords[bar % len(chords)]
        is_final = bar == total_bars - 1
        hold_dur = BAR - (240 if is_final else 48)
        notes.append(MidiNote(start_ticks=bar_start, duration_ticks=hold_dur, pitch=chord[0], velocity=54))
        if is_final:
            for idx, pitch in enumerate(chord[1:], start=1):
                notes.append(MidiNote(start_ticks=bar_start, duration_ticks=hold_dur, pitch=pitch + 12, velocity=48 + idx * 2))
        else:
            for beat, pitch in enumerate(chord):
                notes.append(MidiNote(start_ticks=bar_start + beat * 480, duration_ticks=440, pitch=pitch + 12, velocity=46 + (2 if beat in (0, 2) else 0)))
        control_cc1.append(MidiControlPoint(tick=bar_start, value=24 if bar < 8 else (38 if bar < 16 else 44)))
        control_cc11.append(MidiControlPoint(tick=bar_start, value=78 if bar < 8 else 92))
        control_cc64.append(MidiControlPoint(tick=bar_start, value=110))
        control_cc64.append(MidiControlPoint(tick=bar_start + BAR - 60, value=0))
        pitch_bend.append(MidiControlPoint(tick=bar_start, value=0))
    return MidiClip(
        name="FluidSynth piano accompaniment",
        start_ticks=0,
        duration_ticks=SONG_TICKS,
        notes=notes,
        controller_curves={"cc1": control_cc1, "cc11": control_cc11, "cc64": control_cc64, "pitch_bend": pitch_bend},
    )


def build_longform_project(project_id: str) -> Project:
    project = Project(
        id=project_id,
        title="GPU 长歌验收：星河归途",
        bpm=92.0,
        tempo_map=[
            TempoPoint(ticks=0, bpm=92.0),
            TempoPoint(ticks=CLIP_TICKS, bpm=96.0),
            TempoPoint(ticks=CLIP_TICKS * 2, bpm=92.0),
            TempoPoint(ticks=BAR * 22, bpm=84.0),
        ],
        room_size="choir_16",
        metadata={
            "karaoke_style": {
                "background_theme": "midnight",
                "background_effect": "aurora",
                "background_motion": True,
                "visualizer": "spectrum",
                "visualizer_position": "bottom",
                "visualizer_height": 150,
                "visualizer_opacity": 0.58,
                "font_size": 68,
                "lyric_position": "bottom",
            }
        },
    )
    vocal = Track(
        name="SoulX 长篇人声",
        type=TrackType.VOCAL,
        language="zh",
        reference_voice_path=str(REFERENCE_ZH),
        unison_enabled=True,
        unison_offset_ms=11.0,
        unison_spread=0.28,
        unison_voices=[
            UnisonVoice(reference_voice_path=str(REFERENCE_ZH), gain=1.0),
            UnisonVoice(reference_voice_path=str(REFERENCE_ZH), gain=0.38),
        ],
        volume=0.92,
        room_x=0.12,
        room_distance=0.22,
        effects=[EffectInstance(type="little_reverb", little_reverb=ReverbSettings(preset="hall", wet_percent=18.0))],
    )
    add_longform_vocal(vocal)
    midi = Track(
        name="FluidSynth GM Piano",
        type=TrackType.MIDI,
        midi_program=0,
        volume=0.26,
        pan=-0.10,
        midi_clips=[make_midi_clip()],
    )
    project.tracks.extend([vocal, midi])
    return project


def build_memory_project(project_id: str, round_index: int) -> Project:
    project = Project(id=project_id, title=f"GPU memory loop {round_index}", bpm=120.0, tempo_map=[TempoPoint(ticks=0, bpm=120.0)])
    track = Track(name="Memory audit vocal", type=TrackType.VOCAL, language="zh", reference_voice_path=str(REFERENCE_ZH), volume=0.85)
    lyrics = list("你好世界唱一首歌")
    pitches = [60, 62, 64, 65, 67, 65, 62, 60]
    for index, (lyric, pitch) in enumerate(zip(lyrics, pitches, strict=True)):
        track.notes.append(Note(start_ticks=index * 480, duration_ticks=480, pitch=pitch, lyric=lyric))
    clip = VocalClip(name="Memory audit clip", start_ticks=0, duration_ticks=3840)
    track.vocal_clips.append(clip)
    for note in track.notes:
        note.clip_id = clip.id
    project.tracks.append(track)
    return project


def put_project(base: str, project: Project) -> dict[str, Any]:
    payload = project.model_dump(mode="json")
    return http_json("PUT", f"{base}/api/projects/{project.id}", payload, timeout=120)


def create_project(base: str, title: str) -> str:
    created = http_json("POST", f"{base}/api/projects", {"title": title}, timeout=30)
    return str(created["id"])


def fetch_project(base: str, project_id: str) -> dict[str, Any]:
    return http_json("GET", f"{base}/api/projects/{project_id}", timeout=60)


def ffprobe_json(path: Path) -> dict[str, Any]:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {result.stderr[-500:]}")
    return json.loads(result.stdout)


def encode_mp3(source: Path, output: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        # MPEG-2/2.5 MP3 cannot carry 192 kbps at SoulX's native 24 kHz mono rate.
        # Evidence files are listening artifacts rather than bit-exact DSP inputs, so
        # present them as standard 48 kHz stereo while keeping the 192 kbps contract.
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-ar", "48000", "-ac", "2", "-codec:a", "libmp3lame", "-b:a", "192k", str(output)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"MP3 encode failed for {source}: {result.stderr[-800:]}")
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=sample_rate,channels,bit_rate", "-of", "json", str(output)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if probe.returncode != 0:
        raise RuntimeError(f"MP3 probe failed for {output}: {probe.stderr[-800:]}")
    stream = (json.loads(probe.stdout or "{}").get("streams") or [{}])[0]
    if int(stream.get("sample_rate") or 0) != 48000 or int(stream.get("channels") or 0) != 2 or int(stream.get("bit_rate") or 0) < 190000:
        raise RuntimeError(f"MP3 evidence contract violated for {output}: {stream}")
    return output


def write_spectrogram(source: Path, output: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-lavfi", "showspectrumpic=s=1600x900:legend=1", "-frames:v", "1", str(output)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"spectrogram render failed: {result.stderr[-800:]}")
    return output


def extract_video_frames(video: Path, output_dir: Path, times: list[float]) -> list[str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for index, seconds in enumerate(times, 1):
        output = output_dir / f"karaoke_keyframe_{index}.png"
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{seconds:.2f}", "-i", str(video), "-frames:v", "1", str(output)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode != 0 or not output.exists():
            raise RuntimeError(f"keyframe extraction failed at {seconds}s: {result.stderr[-500:]}")
        written.append(output.name)
    return written


def tail_metrics(path: Path, dry_end_s: float) -> dict[str, Any]:
    data, sr = mono(path)
    start = max(0, int(dry_end_s * sr))
    if len(data) <= start + sr // 2:
        return {"ok": False, "failure": "master ends less than 0.5s after the dry vocal end", "duration_after_dry_end_s": round(max(0.0, len(data) / sr - dry_end_s), 3)}
    windows = []
    for index in range(4):
        a = start + int(index * 0.5 * sr)
        b = min(len(data), a + int(0.5 * sr))
        if b <= a:
            break
        windows.append(float(np.sqrt(np.mean(np.square(data[a:b])))))
    final = data[max(start, len(data) - int(0.08 * sr)):]
    final_rms = float(np.sqrt(np.mean(np.square(final)))) if len(final) else 0.0
    duration_after = len(data) / sr - dry_end_s
    failures = []
    if duration_after < 1.0:
        failures.append("less than 1s of post-dry-vocal decay/export tail")
    if len(windows) >= 2 and windows[0] < 0.002:
        failures.append("first 500ms after dry vocal end is effectively silent")
    if len(windows) >= 2 and windows[1] > max(0.001, windows[0] * 1.25):
        failures.append("tail energy grows rather than naturally decaying")
    if final_rms > max(0.01, (windows[0] if windows else 0.0) * 0.8):
        failures.append("master ends at a high level instead of decaying")
    return {
        "ok": not failures,
        "duration_after_dry_end_s": round(duration_after, 3),
        "half_second_rms": [round(value, 6) for value in windows],
        "final_80ms_rms": round(final_rms, 6),
        "failures": failures,
    }


def seam_metrics(path: Path, times_s: list[float]) -> dict[str, Any]:
    data, sr = mono(path)
    rows = []
    for seconds in times_s:
        center = int(seconds * sr)
        half = int(0.06 * sr)
        a = max(1, center - half)
        b = min(len(data), center + half)
        if b - a < 16:
            continue
        window = data[a:b]
        diffs = np.abs(np.diff(window))
        max_step = float(np.max(diffs)) if len(diffs) else 0.0
        baseline = float(np.percentile(diffs, 95)) if len(diffs) else 0.0
        rows.append({"time_s": round(seconds, 3), "max_sample_step": round(max_step, 6), "p95_sample_step": round(baseline, 6), "ratio": round(max_step / max(1e-9, baseline), 2)})
    worst = max((row["max_sample_step"] for row in rows), default=1.0)
    return {"ok": bool(rows) and worst < 0.22, "worst_max_sample_step": round(worst, 6), "threshold": 0.22, "rows": rows}


def asr_longform(path: Path) -> dict[str, Any]:
    expected = sorted(set(LYRICS))
    # Singing Mandarin is materially harder than speech; use the stronger local
    # Whisper model so intelligibility evidence is not dominated by small-model ASR noise.
    os.environ.setdefault("BDF_STUDIO_WHISPER_MODEL", "medium")
    model_name = os.environ["BDF_STUDIO_WHISPER_MODEL"]
    try:
        words, detected = transcribe_lyric_words(path, "zh")
        transcript = "".join(str(word.get("text", word.get("word", ""))) for word in words).replace(" ", "")
        hits = sum(1 for token in expected if token in transcript)
        score = hits / len(expected)
        return {"ok": score >= 0.5, "score": round(score, 3), "hits": hits, "total": len(expected), "transcript": transcript, "detected_language": detected, "model": model_name, "threshold": 0.5}
    except Exception as exc:
        return {"ok": False, "error": repr(exc), "model": model_name, "threshold": 0.5}


def validate_diagnostics(payload: dict[str, Any]) -> dict[str, Any]:
    required = {"soulx_singer", "acestep_15", "demucs", "piper_tts", "faster_whisper", "fluidsynth_gm"}
    models = {item["id"]: item for item in payload.get("models", [])}
    missing = sorted(required - set(models))
    not_ready = sorted(name for name in required if name in models and models[name].get("status") != "ready")
    failures = []
    if missing:
        failures.append("diagnostics missing model rows: " + ", ".join(missing))
    if not_ready:
        failures.append("diagnostics not ready: " + ", ".join(not_ready))
    if payload.get("fixture_mode"):
        failures.append("server reports fixture mode")
    if payload.get("gpu", {}).get("status") != "ok":
        failures.append("GPU diagnostics not ok: " + str(payload.get("gpu", {}).get("detail")))
    return {"ok": not failures, "failures": failures, "overall_status": payload.get("overall_status"), "required": {name: models.get(name) for name in sorted(required)}}


def start_server(work: Path, port: int) -> tuple[subprocess.Popen, Path]:
    data_dir = work / "server_data"
    shutil.rmtree(data_dir, ignore_errors=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    env = utf8_subprocess_env()
    env.pop("OPENACE_CI_SYNTH_FIXTURE", None)
    env["BDF_STUDIO_DATA_DIR"] = str(data_dir)
    env["OPENACE_PORT"] = str(port)
    log_path = work / "openace_server.log"
    log = log_path.open("w", encoding="utf-8")
    command = [sys.executable, "-m", "uvicorn", "bdf_studio.server.app:app", "--host", "127.0.0.1", "--port", str(port)]
    process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    return process, log_path


def stop_server(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def run_memory_audit(base: str, torch_module) -> dict[str, Any]:
    rounds = []
    for index in range(1, 4):
        project_id = create_project(base, f"GPU memory loop {index}")
        project = build_memory_project(project_id, index)
        put_project(base, project)
        audit = GpuMemoryAudit(torch_module)
        before = audit.start()
        started = time.time()
        vocal_job = submit_and_wait(base, project_id, "vocal", {"track_id": project.tracks[0].id}, f"memory round {index} SVS", 3600)
        bgm_job = submit_and_wait(
            base,
            project_id,
            "vocal2bgm",
            {"track_id": project.tracks[0].id, "caption": "compact bright pop backing for memory audit", "music_track_classes": ["drums", "bass", "keyboard"]},
            f"memory round {index} ACE-Step",
            3600,
        )
        bgm_output = bgm_job.get("output_path")
        separate_job = submit_and_wait(base, project_id, "separate", {"source_audio": bgm_output}, f"memory round {index} Demucs", 3600)
        tail = audit.finish()
        rounds.append({
            "round": index,
            "seconds": round(time.time() - started, 2),
            "jobs": {"svs": vocal_job["id"], "acestep": bgm_job["id"], "demucs": separate_job["id"]},
            "before": before,
            **tail,
        })
        try:
            http_json("DELETE", f"{base}/api/projects/{project_id}", timeout=30)
        except Exception:
            pass
    baseline = rounds[0]["before"].get("nvidia_smi_memory_used_mib")
    cleanup = rounds[-1]["cleanup"].get("nvidia_smi_memory_used_mib")
    growth = None if baseline is None or cleanup is None else cleanup - baseline
    ok = growth is not None and growth <= 512 and all(row["sample_count"] >= 4 for row in rounds)
    return {
        "ok": ok,
        "rounds": rounds,
        "baseline_to_final_cleanup_growth_mib": growth,
        "growth_threshold_mib": 512,
        "note": "Memory-audit rounds intentionally use a compact two-bar project so repeated engine lifecycle leakage is measured without tripling the longform runtime; every round still executes the complete HTTP SVS + ACE-Step + Demucs chain. OpenACE engine inference intentionally runs in child processes; torch.cuda counters are therefore host-process counters (usually zero), while nvidia-smi is the authoritative cross-process CUDA memory measurement.",
    }


def balance_longform_arrangement(project: Project, bgm_job_id: str, layer_job_id: str, text_job_id: str) -> Project:
    """Balance BGM/layer volumes and disable only the standalone text2music/repaint clip."""
    for track in project.tracks:
        if any(clip.created_by_job_id == bgm_job_id for clip in track.clips):
            track.volume = 0.48
            track.mute = False
        if track.created_by_job_id == layer_job_id or any(
            clip.created_by_job_id == layer_job_id for clip in track.clips
        ):
            track.volume = 0.30
            track.mute = False
        for clip in track.clips:
            if clip.created_by_job_id == layer_job_id:
                clip.fade_in_ticks = 240
                clip.fade_out_ticks = 480
            if clip.created_by_job_id == text_job_id:
                clip.disabled = True
    project.touch()
    return project


def run_longform_chain(base: str, work: Path) -> dict[str, Any]:
    project_id = create_project(base, "GPU 长歌验收：星河归途")
    project = build_longform_project(project_id)
    put_project(base, project)
    vocal_track = project.tracks[0]
    result: dict[str, Any] = {"project_id": project_id, "jobs": {}}

    vocal_job = submit_and_wait(base, project_id, "vocal", {"track_id": vocal_track.id}, "longform SoulX SVS+unison", 10800)
    result["jobs"]["svs"] = vocal_job
    current = fetch_project(base, project_id)
    vocal_state = next(track for track in current["tracks"] if track["id"] == vocal_track.id)
    vocal_render = vocal_state.get("render_path") or vocal_job.get("output_path")
    if not vocal_render or not Path(vocal_render).exists():
        raise RuntimeError("longform vocal render missing")
    result["vocal_render_path"] = vocal_render
    result["vocal_render_mode"] = vocal_state.get("vocal_render_mode")

    chorus_start_s = round(project.ticks_to_seconds(CLIP_TICKS), 3)
    chorus_end_s = round(project.ticks_to_seconds(CLIP_TICKS * 2), 3)
    repaint_local_start_s = 8.0
    repaint_local_end_s = 14.0
    repaint_start_s = round(chorus_start_s + repaint_local_start_s, 3)
    repaint_end_s = round(chorus_start_s + repaint_local_end_s, 3)
    result["timeline"] = {
        "chorus_start_s": chorus_start_s,
        "chorus_end_s": chorus_end_s,
        "repaint_arrangement_start_s": repaint_start_s,
        "repaint_arrangement_end_s": repaint_end_s,
        "repaint_local_start_s": repaint_local_start_s,
        "repaint_local_end_s": repaint_local_end_s,
        "phrase1_frame_s": round(project.ticks_to_seconds(1200), 2),
        "chorus_frame_s": round(project.ticks_to_seconds(CLIP_TICKS + 1200), 2),
        "final_chorus_frame_s": round(project.ticks_to_seconds(CLIP_TICKS * 2 + 5760), 2),
    }

    bgm_job = submit_and_wait(
        base,
        project_id,
        "vocal2bgm",
        {
            "track_id": vocal_track.id,
            "caption": "intimate mandarin pop ballad backing, acoustic grand piano chords, warm bass guitar, soft legato strings, light brushed drums, clean studio mix leaving space for lead vocal",
            "music_track_classes": ["drums", "bass", "keyboard", "strings"],
        },
        "longform ACE-Step vocal2bgm",
        10800,
    )
    result["jobs"]["vocal2bgm"] = bgm_job

    text_job = submit_and_wait(
        base,
        project_id,
        "text2music",
        {
            "caption": "instrumental mandarin pop ballad piano and strings interlude, C major, warm emotional, no vocals, coherent long form",
            "lyrics": "[Instrumental]",
            "duration_seconds": 36.0,
            "arrangement_start_ticks": CLIP_TICKS,
        },
        "longform ACE-Step text2music",
        10800,
    )
    result["jobs"]["text2music"] = text_job

    current = fetch_project(base, project_id)
    bgm_clip = next((clip for track in current["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") == bgm_job["id"]), None)
    text_clip = next((clip for track in current["tracks"] for clip in track.get("clips", []) if clip.get("created_by_job_id") == text_job["id"]), None)
    if not bgm_clip or not text_clip:
        raise RuntimeError("ACE-Step generated arrangement clips missing")
    result["ace_clips"] = {"vocal2bgm": bgm_clip, "text2music_before_repaint": text_clip}

    layer_job = submit_and_wait(
        base,
        project_id,
        "instrument-layer",
        {
            "clip_id": bgm_clip["id"],
            "start_s": chorus_start_s,
            "end_s": chorus_end_s,
            "caption": "warm legato chamber strings pad entering softly on the chorus in C major",
            "music_track": "strings",
        },
        "ACE-Step Add a Layer strings",
        10800,
    )
    result["jobs"]["instrument_layer"] = layer_job

    repaint_job = submit_and_wait(
        base,
        project_id,
        "repaint",
        {
            "clip_id": text_clip["id"],
            "start_s": repaint_start_s,
            "end_s": repaint_end_s,
            "caption": "seamlessly repaint this section with delicate C major arpeggiated piano while preserving the surrounding ballad arrangement",
            "repaint_strength": 0.48,
        },
        "ACE-Step repaint",
        10800,
    )
    result["jobs"]["repaint"] = repaint_job

    after_arr = Project.model_validate(fetch_project(base, project_id))
    balance_longform_arrangement(after_arr, bgm_job["id"], layer_job["id"], text_job["id"])
    put_project(base, after_arr)

    balanced = Project.model_validate(fetch_project(base, project_id))
    bgm_matches = [(track, clip) for track in balanced.tracks for clip in track.clips if clip.created_by_job_id == bgm_job["id"]]
    layer_matches = [(track, clip) for track in balanced.tracks for clip in track.clips if clip.created_by_job_id == layer_job["id"]]
    text_clips = [clip for track in balanced.tracks for clip in track.clips if clip.created_by_job_id == text_job["id"]]
    if len(bgm_matches) != 1 or bgm_matches[0][1].disabled or bgm_matches[0][0].mute or abs(bgm_matches[0][0].volume - 0.48) >= 1e-6:
        raise RuntimeError("vocal2bgm clip/track balance check failed after arrangement update")
    if len(layer_matches) != 1 or layer_matches[0][1].disabled or layer_matches[0][0].mute or abs(layer_matches[0][0].volume - 0.30) >= 1e-6:
        raise RuntimeError("instrument-layer clip/track balance check failed after arrangement update")
    if not text_clips or not all(clip.disabled is True for clip in text_clips):
        raise RuntimeError("text2music/repaint clip failed to disable cleanly without muting shared BGM track")

    master_work = work / "master_longform.wav"
    stems_work = work / "stems_longform.zip"
    mp4_work = work / "karaoke_longform.mp4"
    http_download(f"{base}/api/projects/{project_id}/export/wav", master_work, timeout=1200)
    http_download(f"{base}/api/projects/{project_id}/export/stems", stems_work, timeout=1200)
    http_download(f"{base}/api/projects/{project_id}/export/mp4", mp4_work, timeout=1800)
    result["exports"] = {"master_wav": str(master_work), "stems_zip": str(stems_work), "karaoke_mp4": str(mp4_work)}

    separate_job = submit_and_wait(base, project_id, "separate", {"source_audio": str(master_work)}, "longform Demucs separation", 10800)
    result["jobs"]["demucs"] = separate_job
    return result


def analyze_longform(chain: dict[str, Any], work: Path) -> dict[str, Any]:
    failures: list[str] = []
    master = Path(chain["exports"]["master_wav"])
    vocal = Path(chain["vocal_render_path"])
    mp4 = Path(chain["exports"]["karaoke_mp4"])
    stems = Path(chain["exports"]["stems_zip"])
    master_metrics = multichannel_metrics(master)
    failures.extend("master " + item for item in metric_failures(master_metrics))
    ffmpeg_master = _ffmpeg_loudness_measurement(master)
    if abs(ffmpeg_master["input_i"] + 14.0) > 0.3:
        failures.append(f"master loudness {ffmpeg_master['input_i']:.2f} outside -14±0.3 LUFS")
    if ffmpeg_master["input_tp"] >= -1.0:
        failures.append(f"master true peak {ffmpeg_master['input_tp']:.2f} >= -1.0 dBTP")

    vocal_metrics = multichannel_metrics(vocal)
    failures.extend("vocal " + item for item in metric_failures(vocal_metrics))
    project = Project.model_validate(fetch_project(chain["base"], chain["project_id"]))
    vocal_track = project.tracks[0]
    times, f0 = extract_f0(vocal)
    acoustic = rendered_vocal_acoustic_metrics(project, vocal_track.notes, times, f0, pitch_automation=vocal_track.active_vocal_automation().pitch_cents)
    write_acoustic_metrics(work / "longform_vocal_acoustic_metrics.json", acoustic)
    pitch_median = acoustic.get("pitch", {}).get("median_abs_error_cents")
    if pitch_median is None or pitch_median > 45.0:
        failures.append(f"F0 median pitch error {pitch_median} >45 cents/unmeasured")
    xray = work / "longform_vocal_xray.png"
    vocal_mono, vocal_sr = mono(vocal)
    write_diagnostic(xray, project, vocal_track.notes, vocal_mono, vocal_sr, (times, f0), "SoulX-Singer longform SVS + post-render donor breaths + unison", pitch_automation=vocal_track.active_vocal_automation().pitch_cents)

    asr = asr_longform(vocal)
    if not asr.get("ok"):
        failures.append("long vocal ASR intelligibility below threshold")

    dry_end = project.ticks_to_seconds(max(note.end_ticks for note in vocal_track.notes))
    tail = tail_metrics(master, dry_end)
    failures.extend(tail.get("failures", []))

    timeline = chain.get("timeline") or {}
    seam_times = [project.ticks_to_seconds(CLIP_TICKS), project.ticks_to_seconds(CLIP_TICKS * 2)]
    seams = seam_metrics(master, seam_times)
    if not seams["ok"]:
        failures.append("hard click/discontinuity detected at a clip/layer seam")

    text_wav = Path(chain["jobs"]["text2music"]["output_path"])
    repaint_wav = Path(chain["jobs"]["repaint"]["output_path"])
    text_metrics = multichannel_metrics(text_wav)
    repaint_metrics = multichannel_metrics(repaint_wav)
    failures.extend("text2music " + item for item in metric_failures(text_metrics))
    failures.extend("repaint " + item for item in metric_failures(repaint_metrics))
    repaint_seams = seam_metrics(
        repaint_wav,
        [float(timeline.get("repaint_local_start_s", 8.0)), float(timeline.get("repaint_local_end_s", 14.0))],
    )
    if not repaint_seams["ok"]:
        failures.append("hard click/discontinuity detected at repaint seam")

    probe = ffprobe_json(mp4)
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
        "format": probe.get("format", {}),
    }
    if video["width"] != 1920 or video["height"] != 1080:
        failures.append("karaoke MP4 is not 1920x1080")
    if duration_delta > 0.08:
        failures.append(f"karaoke MP4/audio duration delta {duration_delta:.3f}s >0.08s")

    with zipfile.ZipFile(stems) as archive:
        names = archive.namelist()
        stem_info = {name: archive.getinfo(name).file_size for name in names if name.endswith(".wav")}
    stems_report = {"entries": names, "wav_count": len(stem_info), "wav_sizes": stem_info}
    if len(stem_info) < 3 or any(size < 1000 for size in stem_info.values()):
        failures.append("stem export missing expected non-empty vocal/MIDI/ACE stems")

    demucs_job = chain["jobs"]["demucs"]
    demucs_vocal = Path(demucs_job["output_path"])
    demucs_metrics = multichannel_metrics(demucs_vocal)
    if abs(demucs_metrics["duration_s"] - master_metrics["duration_s"]) > 1.0:
        failures.append("Demucs separated vocal duration differs from master by >1s")
    failures.extend("demucs vocal " + item for item in metric_failures(demucs_metrics))

    return {
        "ok": not failures,
        "failures": failures,
        "master": {**master_metrics, "ffmpeg_loudness": ffmpeg_master},
        "vocal": vocal_metrics,
        "f0_acoustic": acoustic,
        "asr": asr,
        "tail": tail,
        "seams": seams,
        "repaint_seams": repaint_seams,
        "text2music": text_metrics,
        "repaint": repaint_metrics,
        "video": video,
        "stems": stems_report,
        "demucs_vocal": demucs_metrics,
        "dry_vocal_end_s": round(dry_end, 3),
        "xray_path": str(xray),
    }


def write_report(report: dict[str, Any]) -> None:
    DOCS_OUT.mkdir(parents=True, exist_ok=True)
    analysis = report.get("analysis", {})
    memory = report.get("memory_audit", {})
    gpu = report.get("gpu", {})
    lines = [
        "# OpenACE 真实 GPU 长篇歌曲验收报告",
        "",
        f"- GPU：`{gpu.get('name', 'unknown')}`，总显存 `{gpu.get('memory_total', 'unknown')}`，驱动 `{gpu.get('driver_version', 'unknown')}`",
        f"- 工程时长/主混音时长：`{analysis.get('master', {}).get('duration_s', 'n/a')}` s",
        f"- 结论：`{'PASS' if report.get('ok') else 'FAIL'}`",
        "- 本验收全程未设置 `OPENACE_CI_SYNTH_FIXTURE`；所有神经渲染均通过真实 HTTP Server + 队列 Worker 执行。",
        "",
        "## 核心客观门禁",
        "",
        "| 项目 | 实测 | 门禁 | 结果 |",
        "|---|---:|---:|---|",
    ]
    loud = analysis.get("master", {}).get("ffmpeg_loudness", {})
    video_delta = analysis.get("video", {}).get("duration_delta_s")
    rows = [
        ("Integrated loudness", f"{loud.get('input_i', float('nan')):.2f} LUFS", "-14.0 ± 0.3", abs(float(loud.get("input_i", -99)) + 14.0) <= 0.3),
        ("True peak", f"{loud.get('input_tp', float('nan')):.2f} dBTP", "< -1.0", float(loud.get("input_tp", 0)) < -1.0),
        ("DC offset", str(analysis.get("master", {}).get("max_abs_dc_offset")), "<= 0.05", float(analysis.get("master", {}).get("max_abs_dc_offset", 1)) <= 0.05),
        ("DC energy ratio", str(analysis.get("master", {}).get("dc_energy_ratio")), "<= 0.05", float(analysis.get("master", {}).get("dc_energy_ratio", 1)) <= 0.05),
        ("Sub-20Hz energy", str(analysis.get("master", {}).get("sub20hz_energy_ratio")), "<= 0.15", float(analysis.get("master", {}).get("sub20hz_energy_ratio", 1)) <= 0.15),
        ("AC RMS", str(analysis.get("master", {}).get("ac_rms")), ">= 0.01", float(analysis.get("master", {}).get("ac_rms", 0)) >= 0.01),
        ("F0 median error", f"{analysis.get('f0_acoustic', {}).get('pitch', {}).get('median_abs_error_cents')} cents", "<= 45", (analysis.get('f0_acoustic', {}).get('pitch', {}).get('median_abs_error_cents') or 999) <= 45),
        ("ASR intelligibility", str(analysis.get("asr", {}).get("score")), ">= 0.50", bool(analysis.get("asr", {}).get("ok"))),
        ("Vocal/MIDI/repaint seam clicks", str(analysis.get("seams", {}).get("worst_max_sample_step")), "< 0.22", bool(analysis.get("seams", {}).get("ok"))),
        ("MP4 duration delta", f"{video_delta} s", "<= 0.08", video_delta is not None and float(video_delta) <= 0.08),
    ]
    for name, measured, gate, ok in rows:
        lines.append(f"| {name} | {measured} | {gate} | {'PASS' if ok else 'FAIL'} |")
    lines.extend([
        "",
        "## 混响/空间尾音",
        "",
        "```json",
        json.dumps(analysis.get("tail", {}), ensure_ascii=False, indent=2),
        "```",
        "",
        "## 显存泄漏审计（3 轮 SVS + ACE-Step + Demucs）",
        "",
        "| 轮次 | 开始前 nvidia-smi MiB | 峰值 MiB | 清理后 MiB | torch allocated peak bytes |",
        "|---:|---:|---:|---:|---:|",
    ])
    for row in memory.get("rounds", []):
        lines.append(
            f"| {row.get('round')} | {row.get('before', {}).get('nvidia_smi_memory_used_mib')} | {row.get('peak', {}).get('nvidia_smi_memory_used_mib')} | {row.get('cleanup', {}).get('nvidia_smi_memory_used_mib')} | {row.get('peak', {}).get('max_memory_allocated_bytes')} |"
        )
    if memory.get("skipped"):
        lines.append("| skipped | n/a | n/a | n/a | n/a |")
        memory_summary = "本轮按要求使用 `--skip-memory-audit` 重渲染长歌音频/视频产物，未重新执行显存泄漏审计。"
    else:
        memory_summary = f"基线到最终清理显存增长：`{memory.get('baseline_to_final_cleanup_growth_mib')} MiB`（阈值 `{memory.get('growth_threshold_mib')} MiB`）。{memory.get('note', '')}"
    lines.extend([
        "",
        memory_summary,
        "",
        "## 证据文件索引",
        "",
        "- `report.json`：机器可读完整指标、job id、显存采样和失败项。",
        "- `master_longform_192k.mp3`：最终长歌主混音（192 kbps）。",
        "- `vocal2bgm_192k.mp3`：ACE-Step vocal2bgm 关键伴奏试听（192 kbps）。",
        "- `demucs_vocal_192k.mp3`：Demucs 分离人声试听（192 kbps）。",
        "- `master_spectrogram.png`：主混音频谱。",
        "- `longform_vocal_xray.png`：长人声 X-ray/F0 对齐诊断。",
        "- `karaoke_keyframe_*.png`：1080p 中文硬字幕卡拉 OK MP4 关键帧截图。",
        "",
        "## 剩余边界",
        "",
    ])
    failures = analysis.get("failures") or report.get("failures") or []
    if failures:
        lines.extend(f"- FAIL/边界：{item}" for item in failures)
    else:
        lines.append("- 本次硬性门禁未发现未通过项；MP4 原始大文件和 WAV 中间文件按要求未提交，仅保留 ffprobe 元数据、关键帧与小体积 MP3。")
    lines.append("")
    (DOCS_OUT / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8891)
    parser.add_argument("--skip-memory-audit", action="store_true")
    parser.add_argument("--keep-work", action="store_true")
    args = parser.parse_args()
    os.environ.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)
    os.environ.pop("OPENACE_CI_SYNTH_FIXTURE", None)
    if (os.environ.get("BDF_STUDIO_CI_SYNTH_FIXTURE") or os.environ.get("OPENACE_CI_SYNTH_FIXTURE")) == "1":
        raise RuntimeError("fixture mode is forbidden for real GPU acceptance")
    WORK_OUT.mkdir(parents=True, exist_ok=True)
    DOCS_OUT.mkdir(parents=True, exist_ok=True)
    torch_module = None
    try:
        import torch

        torch_module = torch
    except Exception:
        torch_module = None
    report: dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "fixture_mode": False,
        "gpu": nvidia_gpu_info(),
        "failures": [],
    }
    process, log_path = start_server(WORK_OUT, args.port)
    base = f"http://127.0.0.1:{args.port}"
    chain: dict[str, Any] | None = None
    try:
        wait_health(base)
        diagnostics = http_json("GET", f"{base}/api/system/diagnostics", timeout=30)
        report["diagnostics"] = diagnostics
        diag_result = validate_diagnostics(diagnostics)
        report["diagnostics_validation"] = diag_result
        if not diag_result["ok"]:
            raise RuntimeError("diagnostics not ready: " + "; ".join(diag_result["failures"]))
        report["memory_audit"] = {"ok": True, "skipped": True} if args.skip_memory_audit else run_memory_audit(base, torch_module)
        chain = run_longform_chain(base, WORK_OUT)
        chain["base"] = base
        report["chain"] = chain
        analysis = analyze_longform(chain, WORK_OUT)
        report["analysis"] = analysis

        master = Path(chain["exports"]["master_wav"])
        bgm = Path(chain["jobs"]["vocal2bgm"]["output_path"])
        demucs = Path(chain["jobs"]["demucs"]["output_path"])
        encode_mp3(master, DOCS_OUT / "master_longform_192k.mp3")
        encode_mp3(bgm, DOCS_OUT / "vocal2bgm_192k.mp3")
        encode_mp3(demucs, DOCS_OUT / "demucs_vocal_192k.mp3")
        write_spectrogram(master, DOCS_OUT / "master_spectrogram.png")
        shutil.copy2(analysis["xray_path"], DOCS_OUT / "longform_vocal_xray.png")
        timeline = chain.get("timeline") or {}
        frame_times = [
            float(timeline.get("phrase1_frame_s", 2.0)),
            float(timeline.get("chorus_frame_s", analysis["dry_vocal_end_s"] * 0.42)),
            float(timeline.get("final_chorus_frame_s", max(1.0, analysis["master"]["duration_s"] - 10.0))),
        ]
        keyframes = extract_video_frames(Path(chain["exports"]["karaoke_mp4"]), DOCS_OUT, frame_times)
        report["artifacts"] = {
            "master_mp3": "master_longform_192k.mp3",
            "vocal2bgm_mp3": "vocal2bgm_192k.mp3",
            "demucs_vocal_mp3": "demucs_vocal_192k.mp3",
            "master_spectrogram": "master_spectrogram.png",
            "vocal_xray": "longform_vocal_xray.png",
            "karaoke_keyframes": keyframes,
        }
        failures = []
        failures.extend(report["memory_audit"].get("failures", []) if isinstance(report["memory_audit"], dict) else [])
        if not report["memory_audit"].get("ok"):
            failures.append("GPU memory audit failed")
        failures.extend(analysis.get("failures", []))
        report["failures"] = failures
        report["ok"] = not failures
    except Exception as exc:
        report["ok"] = False
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["traceback_tail"] = traceback.format_exc()[-5000:]
    finally:
        stop_server(process)
        report["server_log"] = str(log_path)
        report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        if not args.keep_work:
            # Large WAV/MP4 intermediates remain outside Git either way; keeping them is
            # an explicit debugging opt-in rather than the default archival path.
            pass
        (DOCS_OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        write_report(report)
        print(json.dumps({"ok": report.get("ok"), "error": report.get("error"), "failures": report.get("failures")}, ensure_ascii=False, indent=2), flush=True)
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

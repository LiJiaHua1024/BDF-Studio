#!/usr/bin/env python3
"""Pre-release smoke test for the real local DiffSinger ONNX engine (non-fixture).

This script verifies that a real (non-fixture) DiffSinger ONNX voicebank and
vocoder installation can synthesize Mandarin Chinese, English, and Japanese
sentences, mixes the renders into one WAV through FFmpeg, and asserts the audio
is finite, non-silent, below 0 dBFS, and within the expected duration.

Fixture guard
-------------
At startup any fixture-related environment variable (BDF_STUDIO_CI_SYNTH_FIXTURE,
OPENACE_CI_SYNTH_FIXTURE, and the CI fixture delay/failure knobs) is removed
from the process environment before any BDF Studio engine module is imported.
If fixture mode was actively enabled (=1), the script prints the cleared state
and refuses to continue with a non-zero exit code, so a deterministic CI fixture
can never masquerade as real model inference. Fixture mode is re-checked
immediately before and after real synthesis.

Modes
-----
* --dry-run checks Python, required engine Python dependencies, FFmpeg /
  ffprobe, and DiffSinger voicebank/vocoder discovery without running inference
  or writing files. Missing voicebanks are printed as clear warnings and still
  exit 0 when the core Python dependencies and FFmpeg are usable; missing
  required Python dependencies (or FFmpeg) exit non-zero.
* Real mode synthesizes one zh, en, and ja sentence through
  DiffSingerEngine.synthesize, writes per-language WAVs plus a sequential FFmpeg
  amix WAV into --output-dir, validates each output, and prints an audition-file
  path summary.

Exit codes: 0 = pass (dry-run may pass with voicebank warnings), 1 = failure,
2 = fixture mode blocked.
"""
from __future__ import annotations

import argparse
import importlib
import math
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_FIXTURE_BLOCKED = 2

FIXTURE_GATE_ENV_VARS = ("BDF_STUDIO_CI_SYNTH_FIXTURE", "OPENACE_CI_SYNTH_FIXTURE")
FIXTURE_AUX_ENV_VARS = (
    "BDF_STUDIO_CI_FIXTURE_DELAY_SECONDS",
    "OPENACE_CI_FIXTURE_DELAY_SECONDS",
    "BDF_STUDIO_CI_FIXTURE_FAIL_VOCAL_FILE",
    "OPENACE_CI_FIXTURE_FAIL_VOCAL_FILE",
)

# DiffSingerEngine.synthesize allocates ceil((end_s + 0.08) * sample_rate) frames.
DIFFSINGER_TAIL_PADDING_S = 0.08
# Non-silence gates: peak >= -46 dBFS and RMS >= -66 dBFS.
MIN_PEAK_AMPLITUDE = 0.005
MIN_RMS_AMPLITUDE = 0.0005
DEFAULT_GAP_SECONDS = 0.3
DEFAULT_DURATION_TOLERANCE_S = 0.25
DEFAULT_SAMPLE_RATE = 48000
DEFAULT_STEPS = 8
DEFAULT_OUTPUT_DIR = Path(tempfile.gettempdir()) / "bdf_studio_real_engine_smoke"

FFMPEG_INSTALL_HINT = (
    "Install FFmpeg (e.g. 'winget install Gyan.FFmpeg') and restart your terminal "
    "so ffmpeg/ffprobe are available in PATH."
)

REQUIRED_PYTHON_MODULES: tuple[tuple[str, str], ...] = (
    ("numpy", "numeric audio arrays"),
    ("soundfile", "WAV read/write"),
    ("scipy", "DiffSinger signal processing"),
    ("onnxruntime", "ONNX inference sessions"),
    ("yaml", "DiffSinger YAML config/dictionary parsing (PyYAML)"),
    ("pydantic", "Project/Track/Note models"),
    ("pypinyin", "Mandarin G2P in DiffSinger phonemizer"),
    ("cmudict", "English G2P in DiffSinger phonemizer"),
)

# One short sentence per language. Each note is (lyric, midi_pitch, duration_ticks).
# Mandarin notes use single Han characters, Japanese notes single kana, and
# English notes whole words so the existing DiffSinger phonemizer resolves them
# without manual phoneme overrides.
LANGUAGE_SENTENCES: dict[str, dict[str, Any]] = {
    "zh": {
        "label": "Mandarin Chinese",
        "text": "你好世界",
        "notes": (("你", 60, 480), ("好", 64, 480), ("世", 67, 480), ("界", 65, 480)),
    },
    "en": {
        "label": "English",
        "text": "hello world",
        "notes": (("hello", 60, 720), ("world", 67, 720)),
    },
    "ja": {
        "label": "Japanese",
        "text": "さくらのうた",
        "notes": (
            ("さ", 62, 480),
            ("く", 64, 480),
            ("ら", 65, 480),
            ("の", 67, 480),
            ("う", 69, 480),
            ("た", 67, 480),
        ),
    },
}
DEFAULT_LANGUAGES_TEXT = "zh,en,ja"


class SmokeError(RuntimeError):
    """Raised for a clear, user-facing smoke-test failure."""


class FixtureModeError(SmokeError):
    """Raised when fixture mode was requested for a real-engine smoke test."""


@dataclass
class DiscoveryResult:
    data_dir: Path
    voicebanks_dir: Path | None = None
    vocoders_dir: Path | None = None
    vocoders_dir_is_fallback: bool = False
    library: Any | None = None
    voicebanks: list[Any] = field(default_factory=list)
    vocoders: list[Any] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _configure_stdio() -> None:
    """Keep UTF-8 log output stable on legacy Windows console code pages."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def sanitize_fixture_environment() -> list[str]:
    """Remove fixture-related env vars before engine loading; refuse active fixtures.

    Mirrors the repository convention from scripts/render_gpu_studio_demo.py:
    read the fixture gate first, clear the variables, then raise if fixture mode
    was active (so the check can never become dead code after clearing).
    """
    cleared: list[str] = []
    active: list[str] = []
    for name in (*FIXTURE_GATE_ENV_VARS, *FIXTURE_AUX_ENV_VARS):
        raw = os.environ.pop(name, None)
        if raw is None:
            continue
        cleared.append(f"{name}={raw}")
        if name in FIXTURE_GATE_ENV_VARS and raw.strip() == "1":
            active.append(name)
    if cleared:
        print(
            "[fixture-guard] Cleared fixture-related environment variable(s): "
            + ", ".join(cleared),
            flush=True,
        )
    if active:
        raise FixtureModeError(
            "Refusing to run real-engine smoke test: fixture mode was enabled via "
            + ", ".join(f"{name}=1" for name in active)
            + ". Real-engine verification requires non-fixture inference; unset the "
            "variable and rerun."
        )
    return cleared


def assert_real_engine_mode(stage: str) -> None:
    """Defensively re-check fixture env immediately before/after real inference."""
    active: list[str] = []
    for name in FIXTURE_GATE_ENV_VARS:
        raw = os.environ.pop(name, None)
        if raw is None:
            continue
        print(
            f"[fixture-guard] Removed {name}={raw} before {stage}",
            file=sys.stderr,
            flush=True,
        )
        if raw.strip() == "1":
            active.append(name)
    for name in FIXTURE_AUX_ENV_VARS:
        os.environ.pop(name, None)
    if active:
        raise FixtureModeError(
            f"fixture mode became active before {stage} ("
            + ", ".join(f"{name}=1" for name in active)
            + "); refusing to run real DiffSinger inference"
        )


def assert_repo_fixture_disabled(stage: str) -> None:
    """Assert both env-level and repository-module fixture predicates are off."""
    assert_real_engine_mode(stage)
    try:
        from bdf_studio.engines.fixture import fixture_enabled
    except Exception:
        # The fixture module is optional for this check; env guard already ran.
        return
    if fixture_enabled():
        raise FixtureModeError(
            f"bdf_studio.engines.fixture.fixture_enabled() is True before {stage}; "
            "refusing to run real DiffSinger inference"
        )


def bdf_env_get(name: str) -> str:
    """Mirror bdf_studio.core.platform_utils.env_get without importing the package."""
    suffix = name
    for prefix in ("BDF_STUDIO_", "OPENACE_"):
        if suffix.startswith(prefix):
            suffix = suffix[len(prefix) :]
            break
    primary = os.environ.get(f"BDF_STUDIO_{suffix}")
    if primary is not None:
        return primary
    legacy = os.environ.get(f"OPENACE_{suffix}")
    return legacy if legacy is not None else ""


def resolve_data_dir() -> Path:
    raw = bdf_env_get("BDF_STUDIO_DATA_DIR").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return (ROOT / "data").resolve()


def resolve_output_dir(raw: str) -> Path:
    value = str(raw or "").strip()
    if value:
        return Path(value).expanduser().resolve()
    return DEFAULT_OUTPUT_DIR.resolve()


def _no_window_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return {"creationflags": flag} if flag else {}
    return {}


def check_python_dependencies() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for module_name, purpose in REQUIRED_PYTHON_MODULES:
        try:
            module = importlib.import_module(module_name)
            version = str(getattr(module, "__version__", "") or "").strip()
            results.append(
                {
                    "module": module_name,
                    "ok": True,
                    "version": version,
                    "purpose": purpose,
                    "error": "",
                }
            )
        except Exception as exc:
            results.append(
                {
                    "module": module_name,
                    "ok": False,
                    "version": "",
                    "purpose": purpose,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    return results


def import_engine_modules() -> dict[str, Any]:
    from bdf_studio.core.diffsinger_library import DiffSingerLibrary
    from bdf_studio.core.models import Note, Project, Track, TrackType
    from bdf_studio.engines.diffsinger import DiffSingerEngine

    return {
        "DiffSingerLibrary": DiffSingerLibrary,
        "Note": Note,
        "Project": Project,
        "Track": Track,
        "TrackType": TrackType,
        "DiffSingerEngine": DiffSingerEngine,
    }


def check_engine_import() -> tuple[bool, str]:
    try:
        import_engine_modules()
        return True, ""
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def probe_tool_version(executable: str, *, timeout: float = 15.0) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [executable, "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            **_no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout or "").strip().splitlines()
        detail = lines[-1] if lines else ""
        return False, f"exit code {proc.returncode}: {detail}"
    lines = (proc.stdout or proc.stderr or "").strip().splitlines()
    return True, (lines[0].strip() if lines else "version output empty")


def inspect_ffmpeg_tools() -> dict[str, Any]:
    tools: dict[str, Any] = {}
    for name in ("ffmpeg", "ffprobe"):
        path = shutil.which(name)
        tools[name] = path
        tools[f"{name}_ok"] = False
        tools[f"{name}_version"] = ""
        tools[f"{name}_detail"] = ""
        if path:
            ok, detail = probe_tool_version(path)
            tools[f"{name}_ok"] = ok
            if ok:
                tools[f"{name}_version"] = detail
            else:
                tools[f"{name}_detail"] = detail
    return tools


def require_ffmpeg_tools() -> dict[str, Any]:
    tools = inspect_ffmpeg_tools()
    problems: list[str] = []
    for name in ("ffmpeg", "ffprobe"):
        path = tools.get(name)
        if not path:
            problems.append(f"{name} was not found in PATH")
        elif not tools.get(f"{name}_ok"):
            problems.append(f"{name} at {path} failed version probe: {tools.get(f'{name}_detail')}")
    if problems:
        raise SmokeError("FFmpeg preflight failed: " + "; ".join(problems) + ". " + FFMPEG_INSTALL_HINT)
    return tools


def resolve_discovery(voicebank_dir_arg: str | None, vocoder_dir_arg: str | None) -> DiscoveryResult:
    data_dir = resolve_data_dir()
    res = DiscoveryResult(data_dir=data_dir)
    try:
        from bdf_studio.core.diffsinger_library import DiffSingerLibrary, default_diffsinger_dirs
    except Exception as exc:
        res.issues.append(
            "Cannot import bdf_studio.core.diffsinger_library for voicebank discovery: "
            f"{type(exc).__name__}: {exc}"
        )
        return res
    default_vb, default_voc = default_diffsinger_dirs(data_dir)
    explicit_vb = str(voicebank_dir_arg or "").strip()
    explicit_voc = str(vocoder_dir_arg or "").strip()

    if explicit_vb:
        vb_root = Path(explicit_vb).expanduser().resolve()
        res.voicebanks_dir = vb_root
        if not vb_root.exists():
            res.vocoders_dir = Path(explicit_voc).expanduser().resolve() if explicit_voc else default_voc
            res.issues.append(f"--voicebank-dir does not exist: {vb_root}")
            return res
        if not vb_root.is_dir():
            res.vocoders_dir = Path(explicit_voc).expanduser().resolve() if explicit_voc else default_voc
            res.issues.append(f"--voicebank-dir is not a directory: {vb_root}")
            return res
    else:
        vb_root = default_vb
        res.voicebanks_dir = vb_root
        if not vb_root.is_dir():
            res.vocoders_dir = Path(explicit_voc).expanduser().resolve() if explicit_voc else default_voc
            res.issues.append(
                f"No DiffSinger voicebank directory found at {vb_root}. Install/import a DiffSinger "
                "ONNX voicebank, set BDF_STUDIO_DIFFSINGER_DIR, or pass --voicebank-dir."
            )
            return res

    voc_root: Path | None = None
    if explicit_voc:
        voc = Path(explicit_voc).expanduser().resolve()
        res.vocoders_dir = voc
        if not voc.exists():
            res.issues.append(f"--vocoder-dir does not exist: {voc}")
        elif not voc.is_dir():
            res.issues.append(f"--vocoder-dir is not a directory: {voc}")
        else:
            voc_root = voc
    else:
        candidates: list[Path] = []
        if explicit_vb:
            # A single voicebank dir (.../voicebanks/Bank) or the voicebanks root
            # (.../voicebanks) both commonly sit next to a sibling vocoders dir.
            candidates.extend([vb_root.parent / "vocoders", vb_root.parent.parent / "vocoders"])
        candidates.append(default_voc)
        voc_root = next((cand for cand in candidates if cand.is_dir()), None)
        if voc_root is None:
            # Use an already-existing directory so DiffSingerLibrary.__init__ does
            # not create directories during discovery (dry-run must be read-only).
            voc_root = vb_root
            res.vocoders_dir_is_fallback = True
            res.notes.append(
                "No dedicated DiffSinger vocoders directory found; scanning the voicebanks "
                f"directory for bundled vocoders ({vb_root})."
            )
        res.vocoders_dir = voc_root
    if voc_root is None:
        # Explicit --vocoder-dir was invalid: keep the reported path/issue but scan
        # the existing voicebanks directory so discovery can still list banks.
        voc_root = vb_root
        res.vocoders_dir_is_fallback = True

    try:
        library = DiffSingerLibrary(voicebanks_dir=vb_root, vocoders_dir=voc_root)
    except Exception as exc:
        res.issues.append(f"Failed to initialize DiffSingerLibrary: {type(exc).__name__}: {exc}")
        return res
    res.library = library
    try:
        res.voicebanks = list(library.list_voicebanks())
        res.vocoders = list(library.list_vocoders())
    except Exception as exc:
        res.issues.append(f"Failed to scan DiffSinger voicebanks/vocoders: {type(exc).__name__}: {exc}")
        return res

    if not res.voicebanks:
        res.issues.append(f"No DiffSinger voicebank (dsconfig.yaml) was found under {vb_root}.")
    elif not any(bool(bank.ready) for bank in res.voicebanks):
        details = "; ".join(
            f"{bank.id}: {', '.join(bank.warnings) if bank.warnings else 'not ready'}"
            for bank in res.voicebanks
        )
        res.issues.append(f"No ready DiffSinger voicebank found under {vb_root} ({details}).")
    if not res.vocoders:
        res.issues.append(
            "No ready DiffSinger vocoder (vocoder.yaml + ONNX model) was found under "
            f"{voc_root} or bundled in voicebanks."
        )
    return res


def language_supported(bank: Any, lang: str) -> bool:
    lang_norm = str(lang).strip().lower()
    prefix = lang_norm.split("-", 1)[0]
    for code in getattr(bank, "languages", []) or []:
        code_norm = str(code).strip().lower()
        if not code_norm:
            continue
        if code_norm == lang_norm or code_norm.startswith(prefix) or code_norm.split("-", 1)[0] == prefix:
            return True
    return False


def select_voicebank_for_language(banks: list[Any], lang: str, forced_voicebank_id: str = "") -> Any:
    ready = [bank for bank in banks if bool(getattr(bank, "ready", False))]
    if not ready:
        raise SmokeError("no ready DiffSinger voicebank is installed")
    forced = str(forced_voicebank_id or "").strip()
    if forced:
        match = next((bank for bank in banks if str(getattr(bank, "id", "")) == forced), None)
        if match is None:
            available = ", ".join(str(bank.id) for bank in ready) or "(none)"
            raise SmokeError(f"voicebank id '{forced}' was not found (ready voicebanks: {available})")
        if not bool(getattr(match, "ready", False)):
            warnings = "; ".join(getattr(match, "warnings", []) or []) or "not ready"
            raise SmokeError(f"voicebank '{forced}' is not ready: {warnings}")
        return match
    matched = [bank for bank in ready if language_supported(bank, lang)]
    if matched:
        return matched[0]
    available_pairs = ", ".join(
        f"{bank.id} [{'/'.join(getattr(bank, 'languages', []) or []) or 'unknown'}]" for bank in ready
    )
    raise SmokeError(
        f"no ready voicebank supports language '{lang}' (ready voicebanks: {available_pairs})"
    )


def build_render_plan(
    discovery: DiscoveryResult,
    languages: list[str],
    forced_voicebank_id: str = "",
    forced_vocoder_id: str = "",
) -> list[dict[str, Any]]:
    plan: list[dict[str, Any]] = []
    if discovery.library is None:
        for lang in languages:
            plan.append(
                {
                    "lang": lang,
                    "voicebank": None,
                    "vocoder": None,
                    "error": "DiffSinger library is unavailable",
                }
            )
        return plan
    for lang in languages:
        entry: dict[str, Any] = {"lang": lang, "voicebank": None, "vocoder": None, "error": ""}
        try:
            bank = select_voicebank_for_language(discovery.voicebanks, lang, forced_voicebank_id)
            entry["voicebank"] = bank
            entry["vocoder"] = discovery.library.resolve_vocoder_for_voicebank(
                bank,
                vocoder_id=str(forced_vocoder_id or "").strip(),
            )
        except SmokeError as exc:
            entry["error"] = str(exc)
        except Exception as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
        plan.append(entry)
    return plan


def build_smoke_project(
    *,
    lang: str,
    modules: dict[str, Any],
    bpm: float,
    steps: int,
    depth: float,
    voicebank_id: str,
    vocoder_id: str,
) -> tuple[Any, Any, float]:
    spec = LANGUAGE_SENTENCES[lang]
    Project = modules["Project"]
    Track = modules["Track"]
    TrackType = modules["TrackType"]
    Note = modules["Note"]
    project = Project(title=f"BDF Studio real-engine smoke ({lang})", bpm=float(bpm), ppq=480)
    track = Track(
        name=f"DiffSinger smoke {lang}",
        type=TrackType.VOCAL,
        language=lang,
        vocal_engine="diffsinger",
        diffsinger_voicebank_id=voicebank_id,
        diffsinger_vocoder_id=vocoder_id,
        diffsinger_language=lang,
        diffsinger_steps=int(steps),
        diffsinger_depth=float(depth),
    )
    cursor = 0
    for lyric, pitch, duration_ticks in spec["notes"]:
        track.add_note(
            Note(
                start_ticks=cursor,
                duration_ticks=int(duration_ticks),
                pitch=int(pitch),
                lyric=str(lyric),
            )
        )
        cursor += int(duration_ticks)
    project.add_track(track)
    end_s = float(project.ticks_to_seconds(cursor))
    return project, track, end_s


def make_progress_callback(lang: str):
    state = {"bucket": -1}

    def _progress(p: float, message: str = "") -> None:
        try:
            pct = int(round(max(0.0, min(1.0, float(p))) * 100.0))
        except (TypeError, ValueError):
            return
        bucket = pct // 25
        if bucket != state["bucket"]:
            state["bucket"] = bucket
            print(f"    [{lang}] {pct:3d}% {message}", flush=True)

    return _progress


def validate_wav(
    path: Path,
    *,
    label: str,
    expected_sample_rate: int,
    expected_duration_s: float,
    duration_tolerance_s: float,
) -> dict[str, Any]:
    try:
        import numpy as np
        import soundfile as sf
    except Exception as exc:
        raise SmokeError(
            f"{label}: required audio libraries are unavailable: {type(exc).__name__}: {exc}"
        ) from exc
    if not path.is_file():
        raise SmokeError(f"{label}: expected WAV file was not created: {path}")
    file_size = path.stat().st_size
    if file_size <= 0:
        raise SmokeError(f"{label}: WAV file is empty: {path}")
    try:
        data, sample_rate = sf.read(str(path), dtype="float32", always_2d=False)
    except Exception as exc:
        raise SmokeError(f"{label}: failed to read WAV {path}: {type(exc).__name__}: {exc}") from exc
    if int(sample_rate) <= 0:
        raise SmokeError(f"{label}: WAV reports invalid sample rate {sample_rate}: {path}")
    if getattr(data, "size", 0) == 0:
        raise SmokeError(f"{label}: WAV has no audio frames: {path}")

    errors: list[str] = []
    if int(sample_rate) != int(expected_sample_rate):
        errors.append(f"sample_rate={int(sample_rate)} Hz (expected {int(expected_sample_rate)} Hz)")
    frames = int(data.shape[0])
    channels = 1 if data.ndim == 1 else int(data.shape[1])
    finite = bool(np.isfinite(data).all())
    if not finite:
        errors.append("non-finite samples (NaN/Inf) detected")
    peak = float(np.max(np.abs(data))) if finite else float("nan")
    rms = float(np.sqrt(np.mean(np.square(data, dtype=np.float64)))) if finite else float("nan")
    if finite:
        peak_dbfs = 20.0 * math.log10(peak) if peak > 0.0 else float("-inf")
        rms_dbfs = 20.0 * math.log10(rms) if rms > 0.0 else float("-inf")
    else:
        peak_dbfs = float("nan")
        rms_dbfs = float("nan")
    duration_s = frames / float(sample_rate)
    duration_error_s = duration_s - float(expected_duration_s)
    if finite:
        if peak >= 1.0 or peak_dbfs >= 0.0:
            errors.append(f"peak={peak:.6f} ({peak_dbfs:.3f} dBFS) is not below 0 dBFS")
        if peak < MIN_PEAK_AMPLITUDE or rms < MIN_RMS_AMPLITUDE:
            errors.append(
                f"audio appears silent (peak={peak:.6f} [{peak_dbfs:.2f} dBFS], "
                f"rms={rms:.6f} [{rms_dbfs:.2f} dBFS]; require peak>={MIN_PEAK_AMPLITUDE}, "
                f"rms>={MIN_RMS_AMPLITUDE})"
            )
        if abs(duration_error_s) > float(duration_tolerance_s):
            errors.append(
                f"duration={duration_s:.4f}s (expected {float(expected_duration_s):.4f}s, "
                f"delta={duration_error_s:+.4f}s, tolerance=±{float(duration_tolerance_s):.3f}s)"
            )
    if errors:
        raise SmokeError(f"{label} validation failed for {path}: " + "; ".join(errors))
    return {
        "path": str(path),
        "sample_rate": int(sample_rate),
        "frames": frames,
        "channels": channels,
        "duration_s": duration_s,
        "expected_duration_s": float(expected_duration_s),
        "duration_error_s": duration_error_s,
        "peak": peak,
        "peak_dbfs": peak_dbfs,
        "rms": rms,
        "rms_dbfs": rms_dbfs,
        "file_size": file_size,
    }


def mix_vocal_segments(
    ffmpeg_path: str,
    segments: list[dict[str, Any]],
    output_path: Path,
    *,
    sample_rate: int,
    gap_seconds: float,
    timeout_s: float = 600.0,
) -> tuple[list[int], float]:
    if not segments:
        raise SmokeError("cannot mix: no synthesized vocal segments were provided")
    delays_ms: list[int] = []
    offset_s = 0.0
    for segment in segments:
        delays_ms.append(int(round(offset_s * 1000.0)))
        offset_s += float(segment["duration_s"]) + float(gap_seconds)
    expected_duration_s = delays_ms[-1] / 1000.0 + float(segments[-1]["duration_s"])

    input_args: list[str] = []
    filter_chains: list[str] = []
    for index, segment in enumerate(segments):
        input_args.extend(["-i", str(segment["path"])])
        chain = (
            f"[{index}:a]aresample={int(sample_rate)},aformat=sample_fmts=fltp,"
            "pan=stereo|c0=c0|c1=c0"
        )
        if delays_ms[index] > 0:
            chain += f",adelay=delays={delays_ms[index]}:all=1"
        chain += f"[a{index}]"
        filter_chains.append(chain)
    labels = "".join(f"[a{index}]" for index in range(len(segments)))
    filter_complex = ";".join(filter_chains) + (
        f";{labels}amix=inputs={len(segments)}:normalize=0:dropout_transition=0[out]"
    )
    cmd = [
        ffmpeg_path,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-v",
        "error",
        *input_args,
        "-filter_complex",
        filter_complex,
        "-map",
        "[out]",
        "-ar",
        str(int(sample_rate)),
        "-ac",
        "2",
        "-c:a",
        "pcm_s24le",
        str(output_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
            **_no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SmokeError(f"FFmpeg mix invocation failed: {type(exc).__name__}: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-1500:]
        raise SmokeError(f"FFmpeg mix failed with exit code {proc.returncode}: {detail}")
    if not output_path.is_file():
        raise SmokeError(f"FFmpeg mix exited 0 but did not create output: {output_path}")
    if output_path.stat().st_size <= 0:
        raise SmokeError(f"FFmpeg mix created an empty output: {output_path}")
    return delays_ms, expected_duration_s


def run_dry_run(args: argparse.Namespace) -> int:
    sanitize_fixture_environment()
    failures: list[str] = []
    warnings: list[str] = []
    print(
        "BDF Studio real-engine smoke (DiffSinger ONNX) - DRY RUN (no inference, no files written)",
        flush=True,
    )
    print("=" * 72, flush=True)

    print("[1/5] Fixture guard", flush=True)
    print("  fixture mode: OFF (fixture-related environment variables cleared/absent)", flush=True)

    print("[2/5] Python runtime", flush=True)
    py_version = sys.version.split()[0]
    py_ok = sys.version_info >= (3, 10)
    print(
        f"  python: {py_version} ({sys.executable}) -> "
        f"{'OK' if py_ok else 'FAIL: requires Python >= 3.10'}",
        flush=True,
    )
    if not py_ok:
        failures.append(f"Python >= 3.10 required, found {py_version}")

    print("[3/5] Python dependencies", flush=True)
    dep_results = check_python_dependencies()
    for item in dep_results:
        version = f" ({item['version']})" if item["version"] else ""
        if item["ok"]:
            print(f"  - {item['module']}: OK{version} [{item['purpose']}]", flush=True)
        else:
            print(
                f"  - {item['module']}: FAIL [{item['purpose']}] {item['error']}",
                flush=True,
            )
            failures.append(f"Python module '{item['module']}' unavailable: {item['error']}")
    deps_ok = all(item["ok"] for item in dep_results)
    if deps_ok:
        engine_ok, engine_error = check_engine_import()
        if engine_ok:
            print("  - bdf_studio.engines.diffsinger import: OK", flush=True)
        else:
            print(f"  - bdf_studio.engines.diffsinger import: FAIL {engine_error}", flush=True)
            failures.append(f"DiffSinger engine import failed: {engine_error}")
    else:
        print(
            "  - bdf_studio.engines.diffsinger import: SKIPPED (missing Python dependencies)",
            flush=True,
        )

    print("[4/5] FFmpeg / ffprobe", flush=True)
    tools = inspect_ffmpeg_tools()
    for name in ("ffmpeg", "ffprobe"):
        path = tools.get(name)
        if path and tools.get(f"{name}_ok"):
            print(f"  - {name}: OK ({path}; {tools.get(f'{name}_version')})", flush=True)
        elif path:
            detail = tools.get(f"{name}_detail") or "version probe failed"
            print(f"  - {name}: FAIL ({path}; {detail})", flush=True)
            failures.append(f"{name} unusable at {path}: {detail}")
        else:
            print(f"  - {name}: FAIL (not found in PATH)", flush=True)
            failures.append(f"{name} not found in PATH")
    if not tools.get("ffmpeg_ok") or not tools.get("ffprobe_ok"):
        print(f"  hint: {FFMPEG_INSTALL_HINT}", flush=True)

    print("[5/5] DiffSinger voicebank discovery", flush=True)
    discovery: DiscoveryResult | None = None
    if deps_ok:
        try:
            discovery = resolve_discovery(args.voicebank_dir, args.vocoder_dir)
        except Exception as exc:
            message = f"voicebank discovery error: {type(exc).__name__}: {exc}"
            print(f"  WARNING: {message}", flush=True)
            warnings.append(message)
    else:
        print("  SKIPPED (required Python dependencies missing)", flush=True)

    if discovery is not None:
        vb_dir = discovery.voicebanks_dir
        voc_dir = discovery.vocoders_dir
        vb_exists = bool(vb_dir and vb_dir.is_dir())
        voc_exists = bool(voc_dir and voc_dir.is_dir())
        print(f"  data dir: {discovery.data_dir}", flush=True)
        print(
            f"  voicebanks dir: {vb_dir if vb_dir else '(unresolved)'} -> "
            f"{'exists' if vb_exists else 'missing'}",
            flush=True,
        )
        print(
            f"  vocoders dir: {voc_dir if voc_dir else '(unresolved)'} -> "
            f"{'exists' if voc_exists else 'missing'}",
            flush=True,
        )
        for note in discovery.notes:
            print(f"  note: {note}", flush=True)
        ready_banks = [bank for bank in discovery.voicebanks if bank.ready]
        print(
            f"  voicebanks: {len(discovery.voicebanks)} discovered, {len(ready_banks)} ready",
            flush=True,
        )
        for bank in discovery.voicebanks:
            status = "ready" if bank.ready else "NOT READY"
            langs = ",".join(bank.languages) or "(none)"
            mel = bank.mel_spec
            print(
                f"    - [{status}] id={bank.id} name={bank.name} languages={langs} "
                f"mel=({mel.sample_rate}Hz/hop{mel.hop_size}/{mel.num_mel_bins}) "
                f"path={bank.config_path}",
                flush=True,
            )
            if bank.warnings and not bank.ready:
                print(f"      warnings: {'; '.join(bank.warnings)}", flush=True)
        print(f"  vocoders: {len(discovery.vocoders)} discovered", flush=True)
        for voc in discovery.vocoders:
            mel = voc.mel_spec
            print(
                f"    - id={voc.id} name={voc.name} source={voc.source} "
                f"mel=({mel.sample_rate}Hz/hop{mel.hop_size}/{mel.num_mel_bins}) "
                f"path={voc.config_path}",
                flush=True,
            )
        for issue in discovery.issues:
            print(f"  WARNING: {issue}", flush=True)
            warnings.append(issue)
        print("  Language plan preview (no inference):", flush=True)
        if discovery.library is not None and discovery.voicebanks:
            plan = build_render_plan(
                discovery, args.languages, args.voicebank_id, args.vocoder_id
            )
            for entry in plan:
                if entry["error"]:
                    print(f"    {entry['lang']}: WARNING: {entry['error']}", flush=True)
                    if not discovery.issues:
                        warnings.append(f"{entry['lang']}: {entry['error']}")
                else:
                    bank = entry["voicebank"]
                    voc = entry["vocoder"]
                    print(
                        f"    {entry['lang']}: voicebank={bank.id} ({bank.name}) -> "
                        f"vocoder={voc.id} ({voc.name})",
                        flush=True,
                    )
        else:
            print("    skipped (no discovered voicebank)", flush=True)

    print("-" * 72, flush=True)
    print(f"Output dir (not created in dry-run): {resolve_output_dir(args.output_dir)}", flush=True)
    if failures:
        print(
            f"Dry-run result: FAIL ({len(failures)} required check(s) failed; no inference performed)",
            flush=True,
        )
        for item in failures:
            print(f"  FAIL: {item}", flush=True)
        return EXIT_FAIL
    if warnings:
        print(
            f"Dry-run result: PASS WITH WARNINGS ({len(warnings)} warning(s); no inference performed)",
            flush=True,
        )
        return EXIT_OK
    print("Dry-run result: PASS (no inference performed)", flush=True)
    return EXIT_OK


def run_real_smoke(args: argparse.Namespace) -> int:
    sanitize_fixture_environment()
    print("BDF Studio real-engine smoke (DiffSinger ONNX) - REAL INFERENCE MODE", flush=True)
    print("=" * 72, flush=True)
    print("[preflight] fixture mode: OFF (fixture-related environment variables cleared/absent)", flush=True)

    py_version = sys.version.split()[0]
    dep_results = check_python_dependencies()
    failed_deps = [item for item in dep_results if not item["ok"]]
    if failed_deps:
        detail = "; ".join(f"{item['module']} ({item['error']})" for item in failed_deps)
        raise SmokeError(
            "Missing required Python dependencies: "
            + detail
            + ". Install the project environment (e.g. 'pip install -e .' or 'uv sync') and retry."
        )
    try:
        modules = import_engine_modules()
    except Exception as exc:
        raise SmokeError(
            f"Failed to import DiffSinger engine modules: {type(exc).__name__}: {exc}"
        ) from exc
    tools = require_ffmpeg_tools()
    ffmpeg_path = str(tools["ffmpeg"])
    print(
        f"[preflight] python {py_version} ({sys.executable}) OK | "
        f"ffmpeg {tools.get('ffmpeg_version')} ({ffmpeg_path}) | "
        f"ffprobe OK ({tools.get('ffprobe')})",
        flush=True,
    )

    discovery = resolve_discovery(args.voicebank_dir, args.vocoder_dir)
    if discovery.issues:
        raise SmokeError(
            "DiffSinger voicebank/vocoder preflight failed:\n  - "
            + "\n  - ".join([*discovery.issues, *discovery.notes])
        )
    plan = build_render_plan(discovery, args.languages, args.voicebank_id, args.vocoder_id)
    plan_errors = [f"{entry['lang']}: {entry['error']}" for entry in plan if entry["error"]]
    if plan_errors:
        raise SmokeError(
            "Cannot select a ready voicebank and compatible vocoder for every requested language:\n  - "
            + "\n  - ".join(plan_errors)
        )

    print("[preflight] DiffSinger voicebanks:", flush=True)
    for bank in discovery.voicebanks:
        langs = ",".join(bank.languages) or "unknown"
        print(
            f"  - [{'ready' if bank.ready else 'NOT READY'}] id={bank.id} name={bank.name} "
            f"languages={langs} speakers={len(bank.speakers)}",
            flush=True,
        )
    print("[preflight] DiffSinger vocoders:", flush=True)
    for voc in discovery.vocoders:
        mel = voc.mel_spec
        print(
            f"  - id={voc.id} name={voc.name} source={voc.source} "
            f"mel=({mel.sample_rate}Hz/hop{mel.hop_size}/{mel.num_mel_bins})",
            flush=True,
        )
    for note in discovery.notes:
        print(f"[preflight] note: {note}", flush=True)
    print("[preflight] selected language plan:", flush=True)
    for entry in plan:
        bank = entry["voicebank"]
        voc = entry["vocoder"]
        spec = LANGUAGE_SENTENCES[entry["lang"]]
        print(
            f"  - {entry['lang']}: {spec['label']} '{spec['text']}' -> "
            f"voicebank='{bank.id}' ({bank.name}) + vocoder='{voc.id}' ({voc.name})",
            flush=True,
        )

    out_dir = resolve_output_dir(args.output_dir)
    if out_dir.exists() and not out_dir.is_dir():
        raise SmokeError(f"--output-dir exists but is not a directory: {out_dir}")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SmokeError(f"Cannot create output directory {out_dir}: {exc}") from exc

    assert_repo_fixture_disabled("engine initialization")
    DiffSingerEngine = modules["DiffSingerEngine"]
    try:
        engine = DiffSingerEngine(library=discovery.library, force_cpu=bool(args.force_cpu))
    except Exception as exc:
        raise SmokeError(f"Failed to initialize DiffSingerEngine: {type(exc).__name__}: {exc}") from exc
    if type(engine).__module__ != "bdf_studio.engines.diffsinger":
        raise SmokeError(
            f"Refusing unexpected engine implementation {type(engine).__module__}.{type(engine).__name__}; "
            "real DiffSinger engine required"
        )
    try:
        status = engine.status()
    except Exception as exc:
        raise SmokeError(f"Failed to query DiffSingerEngine status: {type(exc).__name__}: {exc}") from exc
    print(
        "[engine] DiffSingerEngine"
        f" | active_provider={status.get('active_provider', '?')}"
        f" | providers={status.get('providers')}"
        f" | available_providers={status.get('available_providers')}"
        f" | gpu_accelerated={status.get('gpu_accelerated')}"
        f" | precision={status.get('precision', '?')}",
        flush=True,
    )

    segments: list[dict[str, Any]] = []
    for entry in plan:
        lang = entry["lang"]
        bank = entry["voicebank"]
        voc = entry["vocoder"]
        spec = LANGUAGE_SENTENCES[lang]
        project, track, end_s = build_smoke_project(
            lang=lang,
            modules=modules,
            bpm=float(args.bpm),
            steps=int(args.steps),
            depth=float(args.depth),
            voicebank_id=str(bank.id),
            vocoder_id=str(voc.id),
        )
        expected_raw_s = end_s + DIFFSINGER_TAIL_PADDING_S
        raw_path = out_dir / f"{lang}_vocal.wav"
        print(
            f"[{lang}] synthesizing {spec['label']} '{spec['text']}' ({len(spec['notes'])} notes, "
            f"expected ~{expected_raw_s:.3f}s @ {args.sample_rate} Hz, steps={args.steps}, depth={args.depth})",
            flush=True,
        )
        assert_repo_fixture_disabled(f"DiffSinger synthesis ({lang})")
        try:
            result = engine.synthesize(
                project,
                track,
                raw_path,
                voicebank_id=str(bank.id),
                vocoder_id=str(voc.id),
                target_sample_rate=int(args.sample_rate),
                steps=int(args.steps),
                depth=float(args.depth),
                progress=make_progress_callback(lang),
            )
        except Exception as exc:
            raise SmokeError(
                f"DiffSinger synthesis failed for language '{lang}' "
                f"(voicebank='{bank.id}', vocoder='{voc.id}'): {type(exc).__name__}: {exc}"
            ) from exc
        assert_repo_fixture_disabled(f"post-synthesis ({lang})")
        if getattr(result, "voicebank_id", "") != bank.id or getattr(result, "vocoder_id", "") != voc.id:
            raise SmokeError(
                f"[{lang}] engine reported unexpected voicebank/vocoder ids: "
                f"{getattr(result, 'voicebank_id', '')!r}/{getattr(result, 'vocoder_id', '')!r}"
            )
        metrics = validate_wav(
            raw_path,
            label=f"{lang} vocal",
            expected_sample_rate=int(args.sample_rate),
            expected_duration_s=expected_raw_s,
            duration_tolerance_s=float(args.duration_tolerance),
        )
        stage_ms = getattr(result, "stage_timings_ms", {}) or {}
        print(
            f"[{lang}] OK: {raw_path}\n"
            f"      duration={metrics['duration_s']:.4f}s (expected {expected_raw_s:.4f}s, "
            f"delta={metrics['duration_error_s']:+.4f}s) | peak={metrics['peak_dbfs']:.2f} dBFS | "
            f"rms={metrics['rms_dbfs']:.2f} dBFS | sr={metrics['sample_rate']} | "
            f"expression_mode={getattr(result, 'expression_mode', '?')} | "
            f"neural_channels={list(getattr(result, 'neural_channels', []) or [])} | "
            f"synth_ms={stage_ms.get('total_ms', '?')}",
            flush=True,
        )
        segments.append(
            {
                "lang": lang,
                "path": raw_path,
                "duration_s": metrics["duration_s"],
                "sample_rate": metrics["sample_rate"],
                "voicebank_id": str(bank.id),
                "vocoder_id": str(voc.id),
                "metrics": metrics,
            }
        )

    mix_path = out_dir / "real_engine_smoke_mix.wav"
    print(
        f"[mix] mixing {len(segments)} vocal segments with FFmpeg "
        f"({float(args.gap_seconds):.3f}s gaps) -> {mix_path}",
        flush=True,
    )
    assert_repo_fixture_disabled("FFmpeg mix")
    delays_ms, expected_mix_s = mix_vocal_segments(
        ffmpeg_path,
        segments,
        mix_path,
        sample_rate=int(args.sample_rate),
        gap_seconds=float(args.gap_seconds),
    )
    mix_metrics = validate_wav(
        mix_path,
        label="mixed WAV",
        expected_sample_rate=int(args.sample_rate),
        expected_duration_s=expected_mix_s,
        duration_tolerance_s=float(args.duration_tolerance),
    )
    print(
        f"[mix] OK: {mix_path}\n"
        f"      duration={mix_metrics['duration_s']:.4f}s (expected {expected_mix_s:.4f}s, "
        f"delta={mix_metrics['duration_error_s']:+.4f}s) | peak={mix_metrics['peak_dbfs']:.2f} dBFS | "
        f"rms={mix_metrics['rms_dbfs']:.2f} dBFS | sr={mix_metrics['sample_rate']} | "
        f"channels={mix_metrics['channels']} | delays_ms={delays_ms}",
        flush=True,
    )

    print("-" * 72, flush=True)
    print("Audition files:", flush=True)
    for segment in segments:
        metrics = segment["metrics"]
        print(
            f"  {segment['lang']}: {segment['path']} (peak {metrics['peak_dbfs']:.2f} dBFS, "
            f"{metrics['duration_s']:.3f}s, voicebank={segment['voicebank_id']}, "
            f"vocoder={segment['vocoder_id']})",
            flush=True,
        )
    print(
        f"  mix: {mix_path} (peak {mix_metrics['peak_dbfs']:.2f} dBFS, "
        f"{mix_metrics['duration_s']:.3f}s)",
        flush=True,
    )
    print(
        f"Result: PASS - {len(segments)} real DiffSinger synthesis renders + FFmpeg mix validated "
        "(no NaN/Inf, non-silent, peak < 0 dBFS, duration delta <= "
        f"{float(args.duration_tolerance):.3f}s; fixture mode OFF).",
        flush=True,
    )
    return EXIT_OK


def _int_range(min_value: int, max_value: int):
    def _parse(raw: str) -> int:
        try:
            value = int(str(raw).strip())
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"expected integer, got {raw!r}") from exc
        if not min_value <= value <= max_value:
            raise argparse.ArgumentTypeError(f"must be between {min_value} and {max_value}, got {value}")
        return value

    return _parse


def _float_range(min_value: float, max_value: float, *, inclusive_min: bool = True):
    def _parse(raw: str) -> float:
        try:
            value = float(str(raw).strip())
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"expected number, got {raw!r}") from exc
        if not math.isfinite(value):
            raise argparse.ArgumentTypeError(f"must be finite, got {raw!r}")
        too_low = value < min_value if inclusive_min else value <= min_value
        if too_low or value > max_value:
            op = ">=" if inclusive_min else ">"
            raise argparse.ArgumentTypeError(
                f"must be {op} {min_value} and <= {max_value}, got {value}"
            )
        return value

    return _parse


def parse_languages(raw: str) -> list[str]:
    parts = [part.strip().lower() for part in str(raw).split(",") if part.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("at least one language is required (choose from zh, en, ja)")
    aliases = {
        "jp": "ja",
        "japanese": "ja",
        "cmn": "zh",
        "mandarin": "zh",
        "chinese": "zh",
        "eng": "en",
        "english": "en",
    }
    languages: list[str] = []
    for part in parts:
        lang = aliases.get(part, part)
        if lang not in LANGUAGE_SENTENCES:
            raise argparse.ArgumentTypeError(
                f"unsupported language {part!r}; supported languages: zh, en, ja"
            )
        if lang not in languages:
            languages.append(lang)
    return languages


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="real_engine_smoke.py",
        description=(
            "Pre-release smoke test for real (non-fixture) local DiffSinger ONNX synthesis "
            "and FFmpeg WAV mixing."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes: 0 = pass (dry-run may pass with voicebank warnings), 1 = failure,\n"
            "2 = fixture mode blocked. Fixture environment variables are always cleared\n"
            "at startup and active fixture mode (BDF_STUDIO_CI_SYNTH_FIXTURE=1) is refused."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Check environment/dependencies/voicebanks only; perform no inference or file writes.",
    )
    parser.add_argument(
        "--voicebank-dir",
        default="",
        help=(
            "Directory containing installed DiffSinger voicebank(s); defaults to auto-discovery "
            "(BDF_STUDIO_DIFFSINGER_DIR or data/diffsinger/voicebanks)."
        ),
    )
    parser.add_argument(
        "--vocoder-dir",
        default="",
        help="Directory containing standalone DiffSinger vocoders; defaults to sibling/configured vocoders dir.",
    )
    parser.add_argument(
        "--voicebank-id",
        default="",
        help="Force a specific installed voicebank id for every requested language.",
    )
    parser.add_argument(
        "--vocoder-id",
        default="",
        help="Force a specific installed vocoder id.",
    )
    parser.add_argument(
        "--output-dir",
        default="",
        help=f"Output directory for WAV files (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--languages",
        type=parse_languages,
        default=DEFAULT_LANGUAGES_TEXT,
        help="Comma-separated languages to synthesize (default: zh,en,ja).",
    )
    parser.add_argument(
        "--steps",
        type=_int_range(1, 200),
        default=DEFAULT_STEPS,
        help=f"DiffSinger diffusion steps (default: {DEFAULT_STEPS}).",
    )
    parser.add_argument(
        "--depth",
        type=_float_range(0.0, 1.0),
        default=1.0,
        help="DiffSinger diffusion depth (default: 1.0).",
    )
    parser.add_argument(
        "--sample-rate",
        type=_int_range(8000, 192000),
        default=DEFAULT_SAMPLE_RATE,
        help=f"Output sample rate in Hz (default: {DEFAULT_SAMPLE_RATE}).",
    )
    parser.add_argument(
        "--bpm",
        type=_float_range(1.0, 360.0),
        default=120.0,
        help="Tempo used to convert note ticks to seconds (default: 120.0).",
    )
    parser.add_argument(
        "--gap-seconds",
        type=_float_range(0.0, 10.0),
        default=DEFAULT_GAP_SECONDS,
        help=f"Silence gap between languages in the mixed WAV (default: {DEFAULT_GAP_SECONDS}).",
    )
    parser.add_argument(
        "--duration-tolerance",
        type=_float_range(0.0, 10.0, inclusive_min=False),
        default=DEFAULT_DURATION_TOLERANCE_S,
        help=f"Allowed duration error in seconds (default: {DEFAULT_DURATION_TOLERANCE_S}).",
    )
    parser.add_argument(
        "--force-cpu",
        action="store_true",
        help="Force CPUExecutionProvider for DiffSinger inference.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Print a full Python traceback on errors.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    # Real-engine guard runs before argument parsing and before importing any
    # BDF Studio module so fixture env can never influence engine selection.
    try:
        sanitize_fixture_environment()
    except FixtureModeError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr, flush=True)
        return EXIT_FIXTURE_BLOCKED
    parser = build_parser()
    args = parser.parse_args(argv)
    if isinstance(args.languages, str):
        args.languages = parse_languages(args.languages)
    try:
        if args.dry_run:
            return run_dry_run(args)
        return run_real_smoke(args)
    except SmokeError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr, flush=True)
        if args.debug:
            traceback.print_exc()
        return EXIT_FAIL
    except KeyboardInterrupt:
        print("[ERROR] interrupted by user", file=sys.stderr, flush=True)
        return 130
    except Exception as exc:
        print(f"[ERROR] unexpected failure: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        if args.debug:
            traceback.print_exc()
        return EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())

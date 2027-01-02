"""Local open-source stem separation backend."""
from __future__ import annotations

import importlib.util
import inspect
import math
import subprocess
from pathlib import Path

import soundfile as sf

from bdf_studio.core.engine_env import (
    engine_python_executable,
    engine_subprocess_env,
    is_isolated_engine_python,
    probe_engine_env,
)
from bdf_studio.core.platform_utils import atomic_copy_file, env_get, utf8_subprocess_env
from bdf_studio.engines.base import EngineUnavailable
from bdf_studio.engines.processes import CancellationToken, run_cancellable
from bdf_studio.engines.vram import VRAMManager, vram_manager

DEFAULT_DEMUCS_TIMEOUT_S = 3600.0
ALLOWED_DEMUCS_MODELS = frozenset({
    "htdemucs",
    "htdemucs_ft",
    "htdemucs_6s",
    "hdemucs_mmi",
    "mdx",
    "mdx_extra",
    "mdx_q",
    "mdx_extra_q",
})


class DemucsStemSeparator:
    """Run Demucs locally and return vocals/no-vocals stems.

    Demucs is an optional production dependency because it pulls a large torch/model
    stack. It is never replaced by synthetic fixture output unless the explicit CI
    fixture environment variable is set.
    """

    def __init__(self, model: str = "htdemucs", vram: VRAMManager | None = None, *, timeout_s: float | None = None):
        model_name = str(model or "").strip()
        if model_name not in ALLOWED_DEMUCS_MODELS:
            raise ValueError(
                f"unsupported Demucs model {model!r}; allowed models: {', '.join(sorted(ALLOWED_DEMUCS_MODELS))}"
            )
        self.model = model_name
        self.vram = vram or vram_manager
        if timeout_s is None:
            raw_timeout = env_get("BDF_STUDIO_DEMUCS_TIMEOUT_S")
            if raw_timeout is not None and raw_timeout.strip():
                try:
                    parsed = float(raw_timeout.strip())
                    self.timeout_s = parsed if math.isfinite(parsed) and parsed > 0.0 else DEFAULT_DEMUCS_TIMEOUT_S
                except ValueError:
                    self.timeout_s = DEFAULT_DEMUCS_TIMEOUT_S
            else:
                self.timeout_s = DEFAULT_DEMUCS_TIMEOUT_S
        else:
            parsed = float(timeout_s)
            if not math.isfinite(parsed) or parsed <= 0.0:
                raise ValueError("timeout_s must be a finite positive number")
            self.timeout_s = parsed

    def _acquire_vram(self, cancellation: CancellationToken | None):
        kwargs: dict[str, object] = {"estimated_gb": 2.0}
        if cancellation is not None:
            try:
                sig = inspect.signature(self.vram.acquire)
                has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
                if "cancel_check" in sig.parameters or has_var_kw:
                    kwargs["cancel_check"] = lambda: cancellation.cancelled
            except (TypeError, ValueError):
                pass
        return self.vram.acquire("demucs-htdemucs", **kwargs)

    def separate(
        self,
        source_audio: Path,
        output_dir: Path,
        cancellation: CancellationToken | None = None,
        progress=None,
        *,
        timeout_s: float | None = None,
    ) -> tuple[Path, Path]:
        demucs_available = (
            bool(probe_engine_env().get("modules", {}).get("demucs"))
            if is_isolated_engine_python()
            else (importlib.util.find_spec("demucs") is not None)
        )
        if not demucs_available:
            raise EngineUnavailable(
                "Demucs is not installed. Install BDF Studio GPU extras (`pip install -e .[gpu]`) "
                "or `pip install demucs` on the local machine; no API key is required."
            )
        if not Path(source_audio).exists():
            raise ValueError(f"source audio does not exist: {source_audio}")
        output_dir.mkdir(parents=True, exist_ok=True)
        command = [
            engine_python_executable(),
            "-m",
            "demucs",
            "-n",
            self.model,
            "--two-stems",
            "vocals",
            "-o",
            str(output_dir),
            str(source_audio),
        ]
        effective_timeout = float(self.timeout_s if timeout_s is None else timeout_s)
        if not math.isfinite(effective_timeout) or effective_timeout <= 0.0:
            raise ValueError("timeout_s must be a finite positive number")
        if progress:
            progress(0.16, "waiting for Demucs VRAM slot")
        with self._acquire_vram(cancellation):
            if progress:
                progress(0.22, "running Demucs htdemucs separation")
            try:
                result = run_cancellable(
                    command,
                    cancellation,
                    env=engine_subprocess_env(include_cache_dirs=True) if is_isolated_engine_python() else utf8_subprocess_env(),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=effective_timeout,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"Demucs separation timed out after {effective_timeout:.0f}s") from exc
        if progress:
            progress(0.78, "collecting Demucs stems")
        if result.returncode != 0:
            raise RuntimeError("Demucs separation failed:\n" + (result.stdout or "")[-3000:])
        stem_dir = output_dir / self.model / Path(source_audio).stem
        vocals = stem_dir / "vocals.wav"
        accompaniment = stem_dir / "no_vocals.wav"
        if not vocals.exists() or not accompaniment.exists():
            raise RuntimeError(f"Demucs did not produce expected stems in {stem_dir}")
        stable_vocals = output_dir / "separated_vocal.wav"
        stable_accompaniment = output_dir / "separated_accompaniment.wav"
        atomic_copy_file(vocals, stable_vocals)
        atomic_copy_file(accompaniment, stable_accompaniment)
        for path in (stable_vocals, stable_accompaniment):
            info = sf.info(str(path))
            if info.frames <= 0:
                raise RuntimeError(f"Demucs produced empty stem: {path}")
        return stable_vocals, stable_accompaniment

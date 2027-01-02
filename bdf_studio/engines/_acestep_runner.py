"""Direct subprocess runner for ACE-Step 1.5 inference without cli.py parameter loss."""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any

BASE_MODEL_TASKS = frozenset({"lego", "extract", "complete"})
_VALID_ACESTEP_DTYPES = frozenset({"float32", "float16", "bfloat16"})


def resolve_runner_cuda_dtype(device: str, requested_precision: str | None = None) -> str | None:
    """Resolve an explicit or pre-Ampere-safe CUDA dtype inside the ACE-Step subprocess."""
    norm_device = str(device or "").strip().lower()
    if norm_device == "cpu":
        os.environ["ACESTEP_DTYPE"] = "float32"
        return "float32"

    try:
        import torch

        cuda_ok = bool(torch.cuda.is_available())
        if cuda_ok:
            cap_major = int(torch.cuda.get_device_capability(0)[0])
            is_rocm = bool(getattr(getattr(torch, "version", None), "hip", None))
            sm_major = (cap_major if cap_major >= 11 else 7) if is_rocm else cap_major
        else:
            sm_major = None
    except Exception:
        cuda_ok = False
        sm_major = None

    raw = str(os.environ.get("ACESTEP_DTYPE") or "").strip().lower()
    if raw in _VALID_ACESTEP_DTYPES:
        if raw == "bfloat16" and not (cuda_ok and sm_major is not None and sm_major >= 8):
            os.environ["ACESTEP_DTYPE"] = "float32"
            return "float32"
        return raw
    if norm_device not in {"auto", "cuda"}:
        return None

    pref_raw = str(
        requested_precision
        if requested_precision is not None
        else (
            os.environ.get("BDF_STUDIO_ACESTEP_PRECISION")
                or ""
        )
    ).strip().lower()
    pref_map = {
        "fp32": "float32",
        "float32": "float32",
        "fp16": "float16",
        "float16": "float16",
        "bf16": "bfloat16",
        "bfloat16": "bfloat16",
    }
    pref = pref_map.get(pref_raw)

    if pref == "float32":
        os.environ["ACESTEP_DTYPE"] = "float32"
        return "float32"
    if pref == "float16":
        resolved = "float16" if cuda_ok else "float32"
        os.environ["ACESTEP_DTYPE"] = resolved
        return resolved
    if pref == "bfloat16":
        resolved = "bfloat16" if (cuda_ok and sm_major is not None and sm_major >= 8) else "float32"
        os.environ["ACESTEP_DTYPE"] = resolved
        return resolved

    if cuda_ok and sm_major is not None and sm_major < 8:
        os.environ["ACESTEP_DTYPE"] = "float32"
        return "float32"
    return None


def validate_generated_audio(path: Path, *, silent_threshold: float = 1e-6) -> None:
    """Reject missing, empty, non-finite, or silent all-zero ACE-Step output WAVs."""
    import numpy as np
    import soundfile as sf

    if not path.exists():
        raise RuntimeError(f"ACE-Step output file missing: {path}")
    try:
        data, _ = sf.read(str(path), always_2d=True)
    except Exception as exc:
        raise RuntimeError(f"ACE-Step produced unreadable audio file {path.name}: {exc}") from exc
    if data.size == 0 or not np.isfinite(data).all():
        raise RuntimeError(f"ACE-Step generated non-finite or empty audio samples in {path.name}")
    if float(np.max(np.abs(data))) <= silent_threshold:
        raise RuntimeError(f"ACE-Step generated silent audio samples in {path.name}")


def enforce_handler_dtype(
    dit_handler: Any,
    forced_dtype_name: str | None,
    *,
    cast_modules: bool = True,
) -> bool:
    """Ensure upstream ACE-Step DiT, VAE, and conditioning latents honor ``forced_dtype_name``.

    Upstream ``InitServiceOrchestratorMixin`` ignores ``ACESTEP_DTYPE`` unless patched, and
    ``MemoryUtilsMixin._get_vae_dtype`` still hardcodes ``torch.float16`` on pre-Ampere GPUs.
    Enforcing the resolved dtype directly on the handler prevents silent fp16 corruption/NaNs.
    """
    normalized = str(forced_dtype_name or "").strip().lower()
    if normalized not in _VALID_ACESTEP_DTYPES:
        return False
    import torch

    dtype_map = {
        "float32": torch.float32,
        "float16": torch.float16,
        "bfloat16": torch.bfloat16,
    }
    target_dtype = dtype_map[normalized]

    def _forced_vae_dtype(device: str | None = None, _dt: torch.dtype = target_dtype) -> torch.dtype:
        if device == "cpu" and _dt != torch.float32:
            return torch.float32
        return _dt

    dit_handler._get_vae_dtype = _forced_vae_dtype
    if not cast_modules:
        return True

    changed = getattr(dit_handler, "dtype", None) != target_dtype
    dit_handler.dtype = target_dtype

    for attr in ("model", "vae", "text_encoder"):
        module = getattr(dit_handler, attr, None)
        if module is None or not hasattr(module, "to"):
            continue
        params = module.parameters() if hasattr(module, "parameters") else ()
        first_param = next(iter(params), None)
        if first_param is None or (first_param.is_floating_point() and first_param.dtype != target_dtype):
            module.to(dtype=target_dtype)
            changed = True

    silence_latent = getattr(dit_handler, "silence_latent", None)
    if (
        silence_latent is not None
        and hasattr(silence_latent, "to")
        and getattr(silence_latent, "dtype", None) != target_dtype
    ):
        dit_handler.silence_latent = silence_latent.to(dtype=target_dtype)
        changed = True

    if changed:
        print(
            f"[bdf_studio._acestep_runner] Enforced ACE-Step dtype={target_dtype} (DiT + VAE)",
            file=sys.stderr,
            flush=True,
        )
    return True


def resolve_model_config_path(
    task_type: str,
    available_models: list[str],
    requested: str | None = None,
) -> str:
    """Resolve the upstream DiT checkpoint directory name for an ACE-Step task."""
    base_required = task_type in BASE_MODEL_TASKS
    if requested:
        if base_required and "base" not in requested.lower():
            raise ValueError(
                f"task_type '{task_type}' requires a base model config (got '{requested}')"
            )
        return requested
    if base_required:
        base_models = [name for name in available_models if "base" in name.lower()]
        if "acestep-v15-base" in base_models:
            return "acestep-v15-base"
        return base_models[0] if base_models else "acestep-v15-base"
    if "acestep-v15-turbo" in available_models:
        return "acestep-v15-turbo"
    return available_models[0] if available_models else "acestep-v15-turbo"


def _filtered_dataclass_kwargs(cfg: dict[str, Any], cls: type[Any]) -> dict[str, Any]:
    names = {field.name for field in dataclasses.fields(cls)}
    return {key: value for key, value in cfg.items() if key in names and value is not None}


def build_generation_params(
    cfg: dict[str, Any],
    params_cls: type[Any],
    task_instructions: dict[str, str] | None = None,
) -> Any:
    """Construct upstream GenerationParams while preserving repaint/cover/lego fields."""
    kwargs = _filtered_dataclass_kwargs(cfg, params_cls)
    task_type = str(cfg.get("task_type") or "text2music")
    if (
        task_instructions
        and task_type in {"text2music", "cover", "repaint"}
        and not str(kwargs.get("instruction") or "").strip()
        and task_type in task_instructions
    ):
        kwargs["instruction"] = task_instructions[task_type]
    return params_cls(**kwargs)


def build_generation_config(cfg: dict[str, Any], config_cls: type[Any]) -> Any:
    """Construct upstream GenerationConfig from matching non-None runner JSON keys."""
    return config_cls(**_filtered_dataclass_kwargs(cfg, config_cls))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BDF Studio ACE-Step 1.5 direct runner")
    parser.add_argument("--config", required=True, help="Path to JSON generation config")
    args = parser.parse_args(argv)

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    from bdf_studio.core.gpu_detection import (
        ensure_windows_rocm_distributed_shim,
        is_torch_rocm_runtime,
    )
    from bdf_studio.engines.downloader import ensure_huggingface_hub_compat

    ensure_huggingface_hub_compat()
    ensure_windows_rocm_distributed_shim()
    from acestep.constants import TASK_INSTRUCTIONS
    from acestep.handler import AceStepHandler
    from acestep.inference import GenerationConfig, GenerationParams, generate_music

    task_type = str(cfg.get("task_type") or "text2music")
    dit_handler = AceStepHandler()
    available = list(dit_handler.get_available_acestep_v15_models() or [])
    model_config = resolve_model_config_path(task_type, available, cfg.get("config_path"))
    device = str(cfg.get("device") or "auto")
    forced_dtype = resolve_runner_cuda_dtype(device, cfg.get("precision"))
    enforce_handler_dtype(dit_handler, forced_dtype, cast_modules=False)
    if cfg.get("use_flash_attention") is not None:
        use_flash_attention = bool(cfg["use_flash_attention"])
    elif os.name == "nt" and is_torch_rocm_runtime():
        use_flash_attention = False
    else:
        try:
            use_flash_attention = bool(dit_handler.is_flash_attention_available(device))
        except Exception:
            use_flash_attention = False

    compile_model = str(os.environ.get("BDF_STUDIO_ACESTEP_COMPILE") or "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    if os.name == "nt" and is_torch_rocm_runtime():
        compile_model = False
    if compile_model:
        try:
            from bdf_studio.core.platform_utils import configure_torch_compile_cache

            configure_torch_compile_cache("torchinductor")
        except Exception:
            pass

    init_result = dit_handler.initialize_service(
        project_root=str(cfg.get("project_root") or os.getcwd()),
        config_path=model_config,
        device=device,
        use_flash_attention=use_flash_attention,
        compile_model=compile_model,
        offload_to_cpu=bool(cfg.get("offload_to_cpu", True)),
        offload_dit_to_cpu=bool(cfg.get("offload_dit_to_cpu", True)),
    )
    if isinstance(init_result, tuple) and len(init_result) >= 2 and not init_result[1]:
        print(f"ACE-Step initialization failed: {init_result[0]}", file=sys.stderr)
        return 1
    enforce_handler_dtype(dit_handler, forced_dtype, cast_modules=True)

    try:
        import torch  # type: ignore

        if torch.cuda.is_available() and device in {"auto", "cuda"}:
            if is_torch_rocm_runtime():
                os.environ.setdefault("MIOPEN_FIND_MODE", "FAST")
            else:
                if hasattr(torch.backends, "cudnn") and hasattr(torch.backends.cudnn, "benchmark"):
                    torch.backends.cudnn.benchmark = True
                if torch.cuda.get_device_capability(0)[0] >= 8:
                    if hasattr(torch.backends, "cuda") and hasattr(torch.backends.cuda, "matmul"):
                        torch.backends.cuda.matmul.allow_tf32 = True
                    if hasattr(torch.backends, "cudnn"):
                        torch.backends.cudnn.allow_tf32 = True
        infer_ctx = torch.inference_mode() if hasattr(torch, "inference_mode") else nullcontext()
    except Exception:
        infer_ctx = nullcontext()

    params = build_generation_params(cfg, GenerationParams, TASK_INSTRUCTIONS)
    gen_config = build_generation_config(cfg, GenerationConfig)
    with infer_ctx:
        result = generate_music(dit_handler, None, params, gen_config, save_dir=str(cfg["save_dir"]))
    if not getattr(result, "success", False):
        error = (
            getattr(result, "error", None)
            or getattr(result, "status_message", None)
            or "ACE-Step generation failed"
        )
        print(error, file=sys.stderr)
        return 1

    produced_paths: list[Path] = []
    for audio in getattr(result, "audios", None) or []:
        path = audio.get("path") if isinstance(audio, dict) else getattr(audio, "path", None)
        if path:
            produced_paths.append(Path(str(path)))
    if not produced_paths:
        print("ACE-Step generation succeeded without producing audio files", file=sys.stderr)
        return 1
    try:
        for audio_path in produced_paths:
            validate_generated_audio(audio_path)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    for audio_path in produced_paths:
        print(f"Generated: {audio_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

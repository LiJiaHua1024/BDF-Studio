"""Direct subprocess runner for ACE-Step 1.5 inference without cli.py parameter loss."""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from pathlib import Path
from typing import Any

BASE_MODEL_TASKS = frozenset({"lego", "extract", "complete"})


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
    parser = argparse.ArgumentParser(description="OpenACE ACE-Step 1.5 direct runner")
    parser.add_argument("--config", required=True, help="Path to JSON generation config")
    args = parser.parse_args(argv)

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    from acestep.constants import TASK_INSTRUCTIONS
    from acestep.handler import AceStepHandler
    from acestep.inference import GenerationConfig, GenerationParams, generate_music

    task_type = str(cfg.get("task_type") or "text2music")
    dit_handler = AceStepHandler()
    available = list(dit_handler.get_available_acestep_v15_models() or [])
    model_config = resolve_model_config_path(task_type, available, cfg.get("config_path"))
    device = str(cfg.get("device") or "auto")
    if cfg.get("use_flash_attention") is not None:
        use_flash_attention = bool(cfg["use_flash_attention"])
    else:
        try:
            use_flash_attention = bool(dit_handler.is_flash_attention_available(device))
        except Exception:
            use_flash_attention = False

    init_result = dit_handler.initialize_service(
        project_root=str(cfg.get("project_root") or os.getcwd()),
        config_path=model_config,
        device=device,
        use_flash_attention=use_flash_attention,
        compile_model=False,
        offload_to_cpu=bool(cfg.get("offload_to_cpu", True)),
        offload_dit_to_cpu=bool(cfg.get("offload_dit_to_cpu", True)),
    )
    if isinstance(init_result, tuple) and len(init_result) >= 2 and not init_result[1]:
        print(f"ACE-Step initialization failed: {init_result[0]}", file=sys.stderr)
        return 1

    params = build_generation_params(cfg, GenerationParams, TASK_INSTRUCTIONS)
    gen_config = build_generation_config(cfg, GenerationConfig)
    result = generate_music(dit_handler, None, params, gen_config, save_dir=str(cfg["save_dir"]))
    if not getattr(result, "success", False):
        error = (
            getattr(result, "error", None)
            or getattr(result, "status_message", None)
            or "ACE-Step generation failed"
        )
        print(error, file=sys.stderr)
        return 1

    for audio in getattr(result, "audios", None) or []:
        path = audio.get("path") if isinstance(audio, dict) else getattr(audio, "path", None)
        if path:
            print(f"Generated: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

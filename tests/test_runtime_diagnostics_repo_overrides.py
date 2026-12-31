"""Regression tests for BDF_STUDIO_ACESTEP_REPO / BDF_STUDIO_SOULX_REPO overrides in runtime diagnostics."""
from __future__ import annotations

from pathlib import Path

from bdf_studio.core import runtime_diagnostics as diag


def _touch(path: Path, data: bytes = b"ok") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_collect_models_status_respects_external_repo_env_overrides(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "repo_root"
    data = tmp_path / "data"
    root.mkdir()
    data.mkdir()

    # Place valid ACE-Step 1.5 and SoulX-Singer layouts completely outside repo_root
    alt_acestep = tmp_path / "external_acestep"
    _touch(alt_acestep / "cli.py")
    _touch(alt_acestep / "acestep" / "inference.py")
    _touch(alt_acestep / "checkpoints" / "acestep-v15-turbo" / "config.json")
    _touch(alt_acestep / "checkpoints" / "acestep-v15-base" / "config.json")

    alt_soulx = tmp_path / "external_soulx"
    _touch(alt_soulx / "cli" / "inference.py")
    _touch(alt_soulx / "pretrained_models" / "SoulX-Singer" / "model.pt")
    _touch(alt_soulx / "pretrained_models" / "SoulX-Singer" / "model-svc.pt")
    _touch(alt_soulx / "pretrained_models" / "SoulX-Singer-Preprocess" / "ready.bin")

    monkeypatch.setenv("BDF_STUDIO_ACESTEP_REPO", str(alt_acestep))
    monkeypatch.setenv("BDF_STUDIO_SOULX_REPO", str(alt_soulx))
    monkeypatch.setattr(diag, "_missing_python_modules", lambda _mods: [])

    models = {item["id"]: item for item in diag._collect_models_status(root, data, cuda_capable=True)}

    assert models["acestep_15"]["status"] == "ready"
    assert models["acestep_15"]["path"] == str(alt_acestep.resolve())
    assert models["acestep_15"]["missing"] == []

    assert models["soulx_singer"]["status"] == "ready"
    assert models["soulx_singer"]["path"] == str(alt_soulx.resolve())
    assert models["soulx_singer"]["missing"] == []

    assert models["soulx_preprocess"]["status"] == "ready"
    assert models["soulx_preprocess"]["path"] == str((alt_soulx / "pretrained_models" / "SoulX-Singer-Preprocess").resolve())
    assert models["soulx_preprocess"]["missing"] == []


def test_collect_models_status_reports_external_missing_paths_without_value_error(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "repo_root"
    data = tmp_path / "data"
    root.mkdir()
    data.mkdir()

    missing_acestep = tmp_path / "missing_acestep"
    missing_soulx = tmp_path / "missing_soulx"
    monkeypatch.setenv("BDF_STUDIO_ACESTEP_REPO", str(missing_acestep))
    monkeypatch.setenv("BDF_STUDIO_SOULX_REPO", str(missing_soulx))
    monkeypatch.setattr(diag, "_missing_python_modules", lambda _mods: [])

    models = {item["id"]: item for item in diag._collect_models_status(root, data, cuda_capable=True)}

    assert models["acestep_15"]["status"] == "missing"
    assert any(str(missing_acestep.resolve()) in entry for entry in models["acestep_15"]["missing"])
    assert models["soulx_singer"]["status"] == "missing"
    assert any(str(missing_soulx.resolve()) in entry for entry in models["soulx_singer"]["missing"])


def test_collect_models_status_falls_back_to_repo_external_when_env_unset(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "repo_root"
    data = tmp_path / "data"
    root.mkdir()
    data.mkdir()
    monkeypatch.delenv("BDF_STUDIO_ACESTEP_REPO", raising=False)
    monkeypatch.delenv("BDF_STUDIO_SOULX_REPO", raising=False)
    monkeypatch.setattr(diag, "_missing_python_modules", lambda _mods: [])

    models = {item["id"]: item for item in diag._collect_models_status(root, data, cuda_capable=True)}

    assert models["acestep_15"]["path"] == str(root / "external" / "ACE-Step-1.5")
    assert models["soulx_singer"]["path"] == str(root / "external" / "SoulX-Singer")

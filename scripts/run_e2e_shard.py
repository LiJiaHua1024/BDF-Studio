"""Run one deterministic modulo shard of Playwright E2E and browser/MV test modules."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

# Non-`*_e2e.py` modules that contain browser/MV tests skipped by the non-E2E test
# job when frontend/dist or Chrome is unavailable. Include them in the Chrome +
# frontend/dist e2e-full shards so they actually execute in CI.
EXTRA_E2E_TEST_MODULES = (
    "test_round10_flash_qa_fixes.py",
    "test_round11_flash_qa_fixes.py",
    "test_round12_flash_qa_fixes.py",
    "test_round13_flash_qa_fixes.py",
    "test_round14_flash_qa_fixes.py",
    "test_round15_flash_qa_fixes.py",
    "test_round16_flash_qa_fixes.py",
    "test_round17_flash_qa_fixes.py",
    "test_bootstrap_install_api.py",
    "test_validate_agents.py",
    "test_mv_export.py",
)


def collect_shard_candidates(tests_dir: Path) -> list[Path]:
    """Return sorted E2E modules plus non-E2E modules with browser/MV coverage."""
    files = set(tests_dir.glob("*_e2e.py"))
    for name in EXTRA_E2E_TEST_MODULES:
        candidate = tests_dir / name
        if candidate.is_file():
            files.add(candidate)
    return sorted(files)


def select_shard_files(tests_dir: Path, shard: int, total: int) -> list[Path]:
    """Return sorted E2E/browser modules assigned to `(shard, total)`."""
    if total < 1:
        raise ValueError(f"--total must be >= 1, got {total}")
    if shard < 0 or shard >= total:
        raise ValueError(f"--shard must be in [0, {total}), got {shard}")
    files = collect_shard_candidates(tests_dir)
    return [path for index, path in enumerate(files) if index % total == shard]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Execute one shard of Playwright E2E tests serially.")
    parser.add_argument("--shard", type=int, required=True, help="Zero-based shard index.")
    parser.add_argument("--total", type=int, default=5, help="Total number of shards.")
    parser.add_argument("--timeout", type=int, default=120, help="Per-test pytest-timeout limit in seconds.")
    parser.add_argument("--tests-dir", type=Path, default=Path("tests"), help="Directory containing *_e2e.py files.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    all_files = collect_shard_candidates(args.tests_dir)
    if not all_files:
        print(f"No E2E or browser/MV test modules found under {args.tests_dir}", file=sys.stderr)
        return 2
    selected = select_shard_files(args.tests_dir, args.shard, args.total)
    print(f"E2E shard {args.shard}/{args.total}: {len(selected)} of {len(all_files)} module(s)")
    for path in selected:
        print(f"  - {path.as_posix()}")
    if not selected:
        return 0
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-o",
        "addopts=",
        "-q",
        f"--timeout={args.timeout}",
        "--tb=short",
        *(str(path) for path in selected),
    ]
    completed = subprocess.run(cmd, check=False)
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())

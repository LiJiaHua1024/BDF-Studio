"""Run one deterministic modulo shard of Playwright E2E test modules."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def select_shard_files(tests_dir: Path, shard: int, total: int) -> list[Path]:
    """Return sorted `*_e2e.py` files assigned to `(shard, total)`."""
    if total < 1:
        raise ValueError(f"--total must be >= 1, got {total}")
    if shard < 0 or shard >= total:
        raise ValueError(f"--shard must be in [0, {total}), got {shard}")
    files = sorted(tests_dir.glob("*_e2e.py"))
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
    all_files = sorted(args.tests_dir.glob("*_e2e.py"))
    if not all_files:
        print(f"No *_e2e.py test modules found under {args.tests_dir}", file=sys.stderr)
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

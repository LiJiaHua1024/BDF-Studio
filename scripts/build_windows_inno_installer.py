"""Build the BDF Studio Windows x64 installer using Inno Setup 7."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TAURI_DIR = REPO_ROOT / "src-tauri"
DEFAULT_ISS = TAURI_DIR / "windows" / "bdf-studio.iss"
DEFAULT_MAIN_EXE = TAURI_DIR / "target" / "release" / "bdf-studio.exe"
DEFAULT_RUNTIME_DIR = TAURI_DIR / "resources" / "runtime"
DEFAULT_OUTPUT_BASENAME = "BDFStudio-Setup-x64"

INNO_SETUP_VERSION = "7.1.1"
MIN_INNO_VERSION = (6, 7, 0)
PINNED_INNO_MIN_VERSION = (7, 0, 0)
INNO_SETUP_URL = (
    "https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe"
)
INNO_SETUP_SHA256 = "8a5a6711c3766a6e5fb74f280ba0e3551e719ce94538d901fdbd1f8f9920b3f0"

_VERSION_LINE_RE = re.compile(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?(?:\.(\d+))?\b")


def _read_tauri_version() -> str:
    conf = json.loads((TAURI_DIR / "tauri.conf.json").read_text(encoding="utf-8"))
    ver = str(conf.get("version") or "").strip()
    if not ver:
        raise RuntimeError("version is missing in src-tauri/tauri.conf.json")
    return ver


def _to_numeric_version(version: str) -> str:
    # Map SemVer core (major.minor.patch) to a 4-part Windows FileVersion (X.Y.Z.0),
    # ignoring prerelease/build identifiers so prerelease labels never collide in segment 4.
    core = re.split(r"[-+]", version.strip(), maxsplit=1)[0]
    nums = re.findall(r"\d+", core)
    parts = [nums[i] if i < len(nums) else "0" for i in range(3)]
    parts.append("0")
    return ".".join(parts)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _download_verified(url: str, dst: Path, expected_sha256: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "BDFStudio-Build/1.0"})
    digest = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=180) as resp, dst.open("wb") as out:
        while chunk := resp.read(256 * 1024):
            digest.update(chunk)
            out.write(chunk)
    actual = digest.hexdigest().lower()
    if actual != expected_sha256.lower():
        dst.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA-256 mismatch for {url}: expected {expected_sha256}, got {actual}"
        )


def _probe_iscc_version(iscc: Path) -> tuple[int, int, int] | None:
    """Return the parsed (major, minor, patch) version of an ISCC.exe binary, or None."""
    try:
        proc = subprocess.run(
            [str(iscc), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode == 0:
        for line in (proc.stdout or "").splitlines():
            match = _VERSION_LINE_RE.match(line)
            if match:
                return (
                    int(match.group(1)),
                    int(match.group(2)),
                    int(match.group(3) or 0),
                )
    return None


def _iscc_meets_version(iscc: Path, min_version: tuple[int, int, int]) -> bool:
    version = _probe_iscc_version(iscc)
    return version is not None and version >= min_version


def _find_iscc(
    inno_dir: Path | None = None,
    *,
    min_version: tuple[int, int, int] = MIN_INNO_VERSION,
    inno_dir_only: bool = False,
) -> Path | None:
    candidates: list[Path] = []
    if inno_dir is not None:
        candidates.append(inno_dir / "ISCC.exe")
    if not inno_dir_only:
        env_iscc = os.environ.get("ISCC_PATH", "").strip()
        if env_iscc:
            candidates.append(Path(env_iscc))
        for env_key, rel_parts in (
            ("ProgramFiles", ("Inno Setup 7",)),
            ("LOCALAPPDATA", ("Programs", "Inno Setup 7")),
            ("ProgramFiles(x86)", ("Inno Setup 7",)),
            ("ProgramFiles(x86)", ("Inno Setup 6",)),
        ):
            root = os.environ.get(env_key, "").strip()
            if root:
                candidates.append(Path(root).joinpath(*rel_parts, "ISCC.exe"))
        which = shutil.which("ISCC") or shutil.which("iscc")
        if which:
            candidates.append(Path(which))

    seen: set[str] = set()
    for cand in candidates:
        key = os.path.normcase(str(cand))
        if key in seen:
            continue
        seen.add(key)
        if cand.is_file() and _iscc_meets_version(cand, min_version):
            return cand
    return None


def _ensure_inno_setup(inno_dir: Path, installer_cache: Path | None = None) -> Path:
    existing = _find_iscc(
        inno_dir,
        min_version=PINNED_INNO_MIN_VERSION,
        inno_dir_only=True,
    )
    if existing is not None:
        return existing

    inno_dir.mkdir(parents=True, exist_ok=True)
    if installer_cache is not None and installer_cache.is_file():
        actual = _sha256_file(installer_cache)
        if actual != INNO_SETUP_SHA256:
            raise RuntimeError(
                f"Cached Inno Setup installer SHA-256 mismatch: expected {INNO_SETUP_SHA256}, got {actual}"
            )
        setup_exe = installer_cache
        cleanup_dir = None
    else:
        cleanup_dir = tempfile.TemporaryDirectory(prefix="bdf-inno-")
        setup_exe = Path(cleanup_dir.name) / f"innosetup-{INNO_SETUP_VERSION}-x64.exe"
        print(f"[inno] Downloading Inno Setup {INNO_SETUP_VERSION}: {INNO_SETUP_URL}")
        _download_verified(INNO_SETUP_URL, setup_exe, INNO_SETUP_SHA256)

    try:
        cmd = [
            str(setup_exe),
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/CURRENTUSER",
            "/NOICONS",
            f"/DIR={inno_dir}",
        ]
        print(f"[inno] Installing Inno Setup {INNO_SETUP_VERSION} into {inno_dir}")
        subprocess.run(cmd, check=True)
    finally:
        if cleanup_dir is not None:
            cleanup_dir.cleanup()

    iscc = inno_dir / "ISCC.exe"
    if not iscc.is_file() or not _iscc_meets_version(iscc, PINNED_INNO_MIN_VERSION):
        raise RuntimeError(
            f"Inno Setup {INNO_SETUP_VERSION} installation completed but valid ISCC.exe was not found at {iscc}"
        )
    return iscc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compile the BDF Studio Inno Setup Windows installer.")
    parser.add_argument("--iss", type=Path, default=DEFAULT_ISS)
    parser.add_argument("--main-exe", type=Path, default=DEFAULT_MAIN_EXE)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME_DIR)
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "dist_tauri")
    parser.add_argument("--output-basename", default=DEFAULT_OUTPUT_BASENAME)
    parser.add_argument("--version", default="")
    parser.add_argument("--min-size-mb", type=float, default=10.0)
    parser.add_argument("--write-sha256", action="store_true")
    parser.add_argument("--ensure-inno-setup", action="store_true")
    parser.add_argument("--inno-dir", type=Path, default=None)
    parser.add_argument("--inno-installer-cache", type=Path, default=None)
    args = parser.parse_args(argv)

    version = args.version.strip() or _read_tauri_version()
    numeric_version = _to_numeric_version(version)
    iss_path = args.iss.resolve()
    main_exe = args.main_exe.resolve()
    runtime_dir = args.runtime_dir.resolve()
    output_dir = args.output_dir.resolve()

    if not iss_path.is_file():
        raise RuntimeError(f"Inno Setup script not found: {iss_path}")
    if not main_exe.is_file():
        raise RuntimeError(f"Main executable not found: {main_exe}")
    if not runtime_dir.is_dir():
        raise RuntimeError(f"Runtime directory not found: {runtime_dir}")

    if args.ensure_inno_setup and args.inno_dir is not None:
        # When an explicit tool directory is requested for CI/repeatable builds, stay strictly
        # inside that directory instead of picking an older system Inno Setup 6 installation.
        iscc = _ensure_inno_setup(args.inno_dir.resolve(), args.inno_installer_cache)
    else:
        iscc = _find_iscc(args.inno_dir)
        if iscc is None:
            if not args.ensure_inno_setup:
                raise RuntimeError(
                    "ISCC.exe (Inno Setup 6.7+ / 7.x) not found. Install Inno Setup 7 or pass --ensure-inno-setup."
                )
            target_dir = args.inno_dir or (Path(tempfile.gettempdir()) / "bdf-inno-setup-7")
            iscc = _ensure_inno_setup(target_dir.resolve(), args.inno_installer_cache)

    output_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(iscc),
        f"/DMyAppVersion={version}",
        f"/DMyAppNumericVersion={numeric_version}",
        f"/DMyMainExe={main_exe}",
        f"/DMyRuntimeDir={runtime_dir}",
        f"/DMyOutputDir={output_dir}",
        f"/DMyOutputBaseFilename={args.output_basename}",
        str(iss_path),
    ]
    print(f"[inno] Compiling {iss_path.name} with {iscc} (version {version})")
    subprocess.run(cmd, check=True)

    out_exe = output_dir / f"{args.output_basename}.exe"
    if not out_exe.is_file():
        raise RuntimeError(f"Expected compiled installer was not created: {out_exe}")
    size = out_exe.stat().st_size
    min_bytes = int(args.min_size_mb * 1024 * 1024)
    if size < min_bytes:
        raise RuntimeError(f"Built installer {out_exe} is unexpectedly small ({size} bytes)")

    digest = _sha256_file(out_exe)
    if args.write_sha256:
        sums_path = output_dir / "SHA256SUMS.txt"
        sums_path.write_text(f"{digest}  {out_exe.name}\n", encoding="utf-8")
    print(f"[inno] Built {out_exe} ({size} bytes, sha256={digest})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

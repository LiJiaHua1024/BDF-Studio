"""Permanent repository-wide compliance guardrail against legacy branding and clone tokens."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_BINARY_SUFFIXES = frozenset({
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".ico",
    ".icns",
    ".wav",
    ".mp3",
    ".mp4",
    ".zip",
    ".woff2",
    ".ttf",
    ".pdf",
    ".gif",
    ".svg",
    ".ape",
    ".pyc",
    ".so",
    ".dll",
    ".exe",
})

# Built via concatenation so this guardrail file never triggers its own checks.
_LEGACY_BRAND_RE = re.compile(r"open[\s_-]?" + r"ace", re.IGNORECASE)
_COMMERCIAL_BRAND_RE = re.compile(r"\bace[\s_-]?" + r"studio\b", re.IGNORECASE)
_LEGACY_CSS_RE = re.compile(r"(?:--|\b)oa" + r"-[a-z0-9-]+")
_LEGACY_FX_RE = re.compile(r"\blittle" + r"_(?:compressor|reverb|deesser|limiter)\b")
_CSS_SCAN_PREFIXES = ("frontend/src/", "frontend/scripts/", "tests/", "scripts/")


def _tracked_files() -> list[str]:
    try:
        output = subprocess.check_output(
            ["git", "ls-files"],
            cwd=REPO_ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return [line.strip() for line in output.splitlines() if line.strip()]
    except Exception:
        return [
            str(path.relative_to(REPO_ROOT)).replace("\\", "/")
            for path in REPO_ROOT.rglob("*")
            if path.is_file() and ".git" not in path.parts and "node_modules" not in path.parts
        ]


def test_zero_legacy_artifacts_or_brand_identifiers():
    files = _tracked_files()
    assert files, "expected non-empty repository file list"

    artifact_hits = [f for f in files if f.startswith("artifacts/")]
    assert not artifact_hits, f"tracked files found under artifacts/: {artifact_hits[:10]}"

    filename_hits = [
        f for f in files if _LEGACY_BRAND_RE.search(f) or _COMMERCIAL_BRAND_RE.search(f)
    ]
    assert not filename_hits, f"legacy branding found in tracked filenames: {filename_hits[:10]}"

    text_hits: list[str] = []
    for rel in files:
        path = REPO_ROOT / rel
        if not path.is_file() or path.suffix.lower() in _BINARY_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if _LEGACY_BRAND_RE.search(line):
                text_hits.append(f"legacy-brand {rel}:{lineno}: {line.strip()[:120]}")
            elif _COMMERCIAL_BRAND_RE.search(line):
                text_hits.append(f"commercial-brand {rel}:{lineno}: {line.strip()[:120]}")
            elif _LEGACY_FX_RE.search(line):
                text_hits.append(f"legacy-fx {rel}:{lineno}: {line.strip()[:120]}")
            elif rel.startswith(_CSS_SCAN_PREFIXES) and _LEGACY_CSS_RE.search(line):
                text_hits.append(f"legacy-css {rel}:{lineno}: {line.strip()[:120]}")
            if len(text_hits) >= 40:
                break
        if len(text_hits) >= 40:
            break

    assert not text_hits, "residual legacy/clone tokens detected:\n" + "\n".join(text_hits)


def test_third_party_open_source_engine_names_preserved():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for expected in ("ACE-Step", "ACE Music", "OpenUtau", "DiffSinger", "SoulX-Singer"):
        assert expected in readme, f"expected third-party open-source engine name {expected!r} in README.md"

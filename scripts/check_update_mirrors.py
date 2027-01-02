"""Probe candidate GitHub release download mirrors and emit release-meta/mirrors.json."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any

import httpx

DEFAULT_REPO = "LiJiaHua1024/BDF-Studio"
DEFAULT_ASSET_NAME = "BDFStudio-Setup-x64.exe"
PROBE_BYTES = 64 * 1024

CANDIDATE_MIRRORS: tuple[dict[str, str], ...] = (
    {"name": "gh-proxy.org", "template": "https://gh-proxy.org/{url}"},
    {"name": "gh.ddlc.top", "template": "https://gh.ddlc.top/{url}"},
    {"name": "ghproxy.net", "template": "https://ghproxy.net/{url}"},
    {"name": "ghfast.top", "template": "https://ghfast.top/{url}"},
    {"name": "gh-proxy.com", "template": "https://gh-proxy.com/{url}"},
    {"name": "ghfile.geekertao.top", "template": "https://ghfile.geekertao.top/{url}"},
    {"name": "gh.geekertao.top", "template": "https://gh.geekertao.top/{url}"},
    {"name": "github.dpik.top", "template": "https://github.dpik.top/{url}"},
    {"name": "gh.felicity.ac.cn", "template": "https://gh.felicity.ac.cn/{url}"},
    {"name": "gh.llkk.cc", "template": "https://gh.llkk.cc/{url}"},
)


def resolve_latest_asset_url(repo: str, asset_name: str, token: str = "") -> str:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "BDFStudio-MirrorCheck/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    with httpx.Client(timeout=15.0, follow_redirects=True) as client:
        resp = client.get(url, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
    for asset in payload.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") == asset_name:
            dl = str(asset.get("browser_download_url") or "").strip()
            if dl:
                return dl
    raise RuntimeError(f"Asset {asset_name} not found in latest release of {repo}")


def probe_mirror(template: str, official_url: str, timeout: float = 12.0) -> dict[str, Any]:
    target = template.replace("{url}", official_url)
    started = time.monotonic()
    try:
        headers = {
            "User-Agent": "BDFStudio-MirrorCheck/1.0",
            "Range": f"bytes=0-{PROBE_BYTES - 1}",
        }
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            with client.stream("GET", target, headers=headers) as resp:
                if resp.status_code not in {200, 206}:
                    return {"ok": False, "reason": f"http_{resp.status_code}"}
                ctype = str(resp.headers.get("content-type") or "").lower()
                if "text/html" in ctype or "application/json" in ctype:
                    return {"ok": False, "reason": f"unexpected_content_type:{ctype}"}
                buf = bytearray()
                for chunk in resp.iter_bytes(chunk_size=16 * 1024):
                    buf.extend(chunk)
                    if len(buf) >= PROBE_BYTES:
                        break
                if len(buf) < 2 or bytes(buf[:2]) != b"MZ":
                    return {"ok": False, "reason": "invalid_pe_header"}
                elapsed = max(0.01, time.monotonic() - started)
                return {
                    "ok": True,
                    "supports_range": resp.status_code == 206,
                    "latency_ms": round(elapsed * 1000),
                }
    except Exception as exc:
        return {"ok": False, "reason": str(exc)[:160]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate GitHub release download mirrors.")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--asset", default=DEFAULT_ASSET_NAME)
    parser.add_argument("--asset-url", default="", help="Override release asset URL to probe.")
    parser.add_argument("--output", required=True, help="Path to write mirrors.json")
    parser.add_argument("--token", default="", help="Optional GitHub token for release lookup")
    args = parser.parse_args(argv)

    asset_url = args.asset_url.strip() or resolve_latest_asset_url(args.repo, args.asset, token=args.token)
    alive: list[dict[str, Any]] = []
    dead: list[dict[str, Any]] = []

    for item in CANDIDATE_MIRRORS:
        result = probe_mirror(item["template"], asset_url)
        if result["ok"]:
            alive.append({
                "name": item["name"],
                "template": item["template"],
                "supports_range": bool(result.get("supports_range")),
                "latency_ms": int(result.get("latency_ms") or 0),
            })
        else:
            dead.append({
                "name": item["name"],
                "template": item["template"],
                "reason": result.get("reason", "unknown"),
            })

    alive.sort(key=lambda entry: (not entry["supports_range"], entry["latency_ms"]))
    payload = {
        "schema_version": 1,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "checked_asset_url": asset_url,
        "github_proxies": [entry["template"] for entry in alive],
        "mirrors": alive,
        "unavailable": dead,
    }
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Mirror check finished: {len(alive)} alive, {len(dead)} unavailable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

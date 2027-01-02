"""Probe candidate GitHub release download mirrors and emit release-meta/mirrors.json."""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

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


def _validate_https_url(url: str) -> str | None:
    parsed = urlparse(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or not host or host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return None
    return str(url).strip()


def resolve_latest_asset_info(repo: str, asset_name: str, token: str = "") -> tuple[str, int]:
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
            raw_size = asset.get("size")
            size = int(raw_size) if isinstance(raw_size, (int, float)) and int(raw_size) > 0 else 0
            if dl:
                return dl, size
    raise RuntimeError(f"Asset {asset_name} not found in latest release of {repo}")


def resolve_latest_asset_url(repo: str, asset_name: str, token: str = "") -> str:
    url, _size = resolve_latest_asset_info(repo, asset_name, token=token)
    return url


def _parse_total_size(resp: httpx.Response) -> int | None:
    if resp.status_code == 206:
        cr = str(resp.headers.get("content-range") or "").strip()
        if "/" in cr:
            tail = cr.rsplit("/", 1)[-1].strip()
            if tail.isdigit() and int(tail) > 0:
                return int(tail)
    elif resp.status_code == 200:
        cl = str(resp.headers.get("content-length") or "").strip()
        if cl.isdigit() and int(cl) > 0:
            return int(cl)
    return None


def probe_mirror(template: str, official_url: str, timeout: float = 12.0, expected_size: int = 0) -> dict[str, Any]:
    current_url = _validate_https_url(template.replace("{url}", official_url))
    if not current_url:
        return {"ok": False, "reason": "invalid_https_url"}
    started = time.monotonic()
    try:
        headers = {
            "User-Agent": "BDFStudio-MirrorCheck/1.0",
            "Range": f"bytes=0-{PROBE_BYTES - 1}",
        }
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            for _ in range(7):
                with client.stream("GET", current_url, headers=headers) as resp:
                    if resp.status_code in {301, 302, 303, 307, 308}:
                        location = resp.headers.get("location")
                        if not location:
                            return {"ok": False, "reason": "redirect_missing_location"}
                        next_url = _validate_https_url(urljoin(current_url, location))
                        if not next_url:
                            return {"ok": False, "reason": "untrusted_redirect"}
                        current_url = next_url
                        continue
                    if resp.status_code not in {200, 206}:
                        return {"ok": False, "reason": f"http_{resp.status_code}"}
                    ctype = str(resp.headers.get("content-type") or "").lower()
                    if "text/html" in ctype or "application/json" in ctype:
                        return {"ok": False, "reason": f"unexpected_content_type:{ctype}"}
                    total_size = _parse_total_size(resp)
                    if expected_size > 0 and total_size is not None and total_size != expected_size:
                        return {"ok": False, "reason": f"size_mismatch:{total_size}!={expected_size}"}
                    buf = bytearray()
                    for chunk in resp.iter_bytes(chunk_size=16 * 1024):
                        buf.extend(chunk)
                        if len(buf) >= PROBE_BYTES or (time.monotonic() - started) > timeout:
                            break
                    if (time.monotonic() - started) > timeout and len(buf) < PROBE_BYTES:
                        return {"ok": False, "reason": "probe_timeout"}
                    if len(buf) < 2 or bytes(buf[:2]) != b"MZ":
                        return {"ok": False, "reason": "invalid_pe_header"}
                    elapsed = max(0.01, time.monotonic() - started)
                    return {
                        "ok": True,
                        "supports_range": resp.status_code == 206,
                        "latency_ms": round(elapsed * 1000),
                    }
            return {"ok": False, "reason": "too_many_redirects"}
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

    if args.asset_url.strip():
        asset_url = args.asset_url.strip()
        expected_size = 0
    else:
        asset_url, expected_size = resolve_latest_asset_info(args.repo, args.asset, token=args.token)
    alive: list[dict[str, Any]] = []
    dead: list[dict[str, Any]] = []

    for item in CANDIDATE_MIRRORS:
        result = probe_mirror(item["template"], asset_url, expected_size=expected_size)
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

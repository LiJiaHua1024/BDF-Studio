"""End-to-end tests for in-app release checking, mirror racing, resumable multi-part downloads, and install prep."""
from __future__ import annotations

import hashlib
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

from bdf_studio.core.update_check import (
    GitHubUpdateChecker,
    build_candidate_download_urls,
    race_download_sources,
)
from bdf_studio.server import app as server_app


def _make_fake_installer(size: int = 512 * 1024) -> tuple[bytes, str]:
    header = b"MZ" + b"\x90\x00" + b"BDFSTUDIO-INSTALLER-TEST"
    pattern = bytes(range(256))
    repeat = (size - len(header)) // len(pattern) + 1
    payload = (header + pattern * repeat)[:size]
    return payload, hashlib.sha256(payload).hexdigest().lower()


class _RangeServer:
    def __init__(self, payload: bytes, *, serve_html: bool = False, support_range: bool = True) -> None:
        self.payload = payload
        self.serve_html = serve_html
        self.support_range = support_range
        self.range_requests = 0

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format, *_args):
                return

            def do_GET(self):
                if parent.serve_html:
                    body = b"<html><body>proxy error</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                range_header = self.headers.get("Range")
                if parent.support_range and range_header:
                    m = re.match(r"bytes=(\d+)-(\d*)", range_header.strip())
                    if m:
                        parent.range_requests += 1
                        start = int(m.group(1))
                        end = int(m.group(2)) if m.group(2) else len(parent.payload) - 1
                        end = min(end, len(parent.payload) - 1)
                        chunk = parent.payload[start : end + 1]
                        self.send_response(206)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(parent.payload)}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        self.wfile.write(chunk)
                        return

                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(parent.payload)))
                self.end_headers()
                self.wfile.write(parent.payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/BDFStudio-Setup-x64.exe"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _RangeServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._server.shutdown()
        self._server.server_close()


def _wait_for(predicate, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_latest_json_parsing_preferences_and_cache_cleanup(tmp_path: Path):
    cache_dir = tmp_path / "updates" / "cache"
    cache_dir.mkdir(parents=True)
    stale_old = cache_dir / "BDFStudio-0.1.0-Setup-x64.exe"
    stale_current = cache_dir / "BDFStudio-0.1.1-Setup-x64.exe"
    newer_keep = cache_dir / "BDFStudio-0.2.0-Setup-x64.exe"
    for p in (stale_old, stale_current, newer_keep):
        p.write_bytes(b"MZtest")

    payload_bytes, sha = _make_fake_installer(64 * 1024)
    newer_keep.write_bytes(payload_bytes)

    def fake_fetch(_url, _timeout):
        return {
            "version": "0.2.0",
            "tag_name": "v0.2.0",
            "published_at": "2027-01-03T00:00:00Z",
            "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
            "notes": "## Changes\n- Fixed bug",
            "assets": {
                "windows_nsis": {
                    "name": "BDFStudio-Setup-x64.exe",
                    "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
                    "size": len(payload_bytes),
                    "sha256": sha,
                }
            },
        }

    checker = GitHubUpdateChecker(
        current_version="0.1.1",
        fetcher=fake_fetch,
        data_dir=tmp_path,
        can_auto_install=True,
    )
    assert not stale_old.exists()
    assert not stale_current.exists()
    assert newer_keep.exists()

    checker.start(force=True)
    assert _wait_for(lambda: checker.status()["status"] == "update_available")
    st = checker.status()
    assert st["latest_version"] == "0.2.0"
    assert st["release_notes"] == "## Changes\n- Fixed bug"
    assert st["asset_sha256"] == sha
    assert st["download"]["status"] == "ready"
    assert st["download"]["has_cached_installer"] is True

    # Ignore version & reopen project persistence.
    checker.update_preferences(auto_check=False, ignored_version="v0.2.0", pending_reopen_project_id="proj-abc")
    st2 = checker.status()
    assert st2["auto_check"] is False
    assert st2["ignored_version"] == "0.2.0"
    assert st2["is_ignored"] is True
    assert checker.consume_pending_reopen_project() == "proj-abc"
    assert checker.consume_pending_reopen_project() is None

    # Auto check respects auto_check=False.
    checker2 = GitHubUpdateChecker(current_version="0.1.1", fetcher=fake_fetch, data_dir=tmp_path, can_auto_install=True)
    assert checker2.status()["auto_check"] is False
    assert checker2.start(auto=True)["status"] == "idle"


def test_mirror_racing_rejects_html_proxy_and_downloads_verified_installer(tmp_path: Path):
    payload, sha = _make_fake_installer(256 * 1024)
    events: list[tuple[str, dict]] = []

    class BusStub:
        def publish(self, name: str, data: dict):
            events.append((name, data))

    with _RangeServer(payload, serve_html=True) as bad_proxy, _RangeServer(payload, support_range=True) as good_srv:
        # Verify mirror prober rejects HTML error page even on HTTP 200 and picks valid PE stream.
        candidates = [
            {"url": bad_proxy.url, "label": "bad-html-proxy", "kind": "mirror"},
            {"url": good_srv.url, "label": "good-local", "kind": "official"},
        ]
        ranked = race_download_sources(candidates, timeout=2.0, require_mz=True)
        assert len(ranked) == 1
        assert ranked[0]["label"] == "good-local"
        assert ranked[0]["supports_range"] is True

        def fake_fetch(_url, _timeout):
            return {
                "version": "0.2.0",
                "tag_name": "v0.2.0",
                "published_at": "2027-01-03T00:00:00Z",
                "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
                "notes": "- Faster engine",
                "assets": {
                    "windows_nsis": {
                        "name": "BDFStudio-Setup-x64.exe",
                        "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
                        "size": len(payload),
                        "sha256": sha,
                    }
                },
            }

        def fake_probe(_cand):
            return {
                "url": good_srv.url,
                "origin_url": good_srv.url,
                "label": "good-local",
                "kind": "official",
                "supports_range": True,
                "total_size": len(payload),
                "speed_bps": 10_000_000.0,
                "latency_s": 0.01,
            }

        checker = GitHubUpdateChecker(
            current_version="0.1.1",
            fetcher=fake_fetch,
            data_dir=tmp_path,
            event_bus=BusStub(),
            can_auto_install=True,
            mirror_fetcher=lambda _t: [],
            source_prober=fake_probe,
        )
        checker.start(force=True)
        assert _wait_for(lambda: checker.status()["status"] == "update_available")

        checker.start_download()
        assert _wait_for(lambda: checker.status()["download"]["status"] == "ready")
        dl = checker.status()["download"]
        assert dl["downloaded_bytes"] == len(payload)
        assert dl["total_bytes"] == len(payload)
        assert dl["has_cached_installer"] is True
        assert any(name == "system_update" for name, _ in events)

        prepared = checker.prepare_install(reopen_project_id="proj-42")
        assert prepared["ok"] is True
        assert prepared["args"] == [
            "/SILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/CLOSEAPPLICATIONS",
            "/FORCECLOSEAPPLICATIONS",
            "/BDF_AUTOSTART",
        ]
        assert Path(prepared["installer_path"]).is_file()
        assert checker.consume_pending_reopen_project() == "proj-42"


def test_checksum_mismatch_deletes_corrupted_file(tmp_path: Path):
    payload, _real_sha = _make_fake_installer(128 * 1024)
    wrong_sha = "0" * 64

    with _RangeServer(payload, support_range=True) as srv:
        def fake_fetch(_url, _timeout):
            return {
                "version": "0.2.0",
                "tag_name": "v0.2.0",
                "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
                "assets": {
                    "windows_nsis": {
                        "name": "BDFStudio-Setup-x64.exe",
                        "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
                        "size": len(payload),
                        "sha256": wrong_sha,
                    }
                },
            }

        def fake_probe(_cand):
            return {
                "url": srv.url,
                "origin_url": srv.url,
                "label": "local",
                "kind": "official",
                "supports_range": True,
                "total_size": len(payload),
                "speed_bps": 5_000_000.0,
                "latency_s": 0.01,
            }

        checker = GitHubUpdateChecker(
            current_version="0.1.1",
            fetcher=fake_fetch,
            data_dir=tmp_path,
            can_auto_install=True,
            mirror_fetcher=lambda _t: [],
            source_prober=fake_probe,
        )
        checker.start(force=True)
        assert _wait_for(lambda: checker.status()["status"] == "update_available")
        checker.start_download()
        assert _wait_for(lambda: checker.status()["download"]["status"] == "error")
        assert checker.status()["download"]["error_code"] == "checksum_mismatch"
        assert list((tmp_path / "updates" / "cache").glob("*.part")) == []
        assert list((tmp_path / "updates" / "cache").glob("*.exe")) == []


def test_insufficient_disk_space_blocks_download_before_writing(tmp_path: Path, monkeypatch):
    payload, sha = _make_fake_installer(128 * 1024)

    def fake_fetch(_url, _timeout):
        return {
            "version": "0.2.0",
            "tag_name": "v0.2.0",
            "html_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/tag/v0.2.0",
            "assets": {
                "windows_nsis": {
                    "name": "BDFStudio-Setup-x64.exe",
                    "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
                    "size": len(payload),
                    "sha256": sha,
                }
            },
        }

    def fake_probe(_cand):
        return {
            "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
            "origin_url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe",
            "label": "GitHub",
            "kind": "official",
            "supports_range": True,
            "total_size": len(payload),
            "speed_bps": 5_000_000.0,
            "latency_s": 0.01,
        }

    import shutil
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(1024, 900, 124))

    checker = GitHubUpdateChecker(
        current_version="0.1.1",
        fetcher=fake_fetch,
        data_dir=tmp_path,
        can_auto_install=True,
        mirror_fetcher=lambda _t: [],
        source_prober=fake_probe,
    )
    checker.start(force=True)
    assert _wait_for(lambda: checker.status()["status"] == "update_available")
    checker.start_download()
    assert _wait_for(lambda: checker.status()["download"]["status"] == "error")
    dl = checker.status()["download"]
    assert dl["error_code"] == "insufficient_disk_space"
    assert dl["available_bytes"] == 124
    assert dl["required_bytes"] > 124


def test_build_candidate_download_urls_orders_and_filters_https():
    official = "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.0/BDFStudio-Setup-x64.exe"
    urls = build_candidate_download_urls(
        official,
        mirror_templates=["https://ghfast.top/{url}", "http://insecure.example/{url}"],
        prefer_mirrors=True,
    )
    assert [u["label"] for u in urls] == ["ghfast.top", "GitHub"]


def test_update_endpoints_preferences_and_remote_mode_guard(monkeypatch, tmp_path: Path):
    checker = GitHubUpdateChecker(current_version="0.1.1", data_dir=tmp_path, can_auto_install=True)
    monkeypatch.setattr(server_app, "update_checker", checker)
    client = TestClient(server_app.app)

    resp = client.put("/api/system/update/preferences", json={"auto_check": False, "ignored_version": "0.2.0"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["auto_check"] is False
    assert body["ignored_version"] == "0.2.0"

    monkeypatch.setattr(server_app, "_REMOTE_MODE_OVERRIDE", True)
    try:
        dl_resp = client.post("/api/system/update/download", json={"use_china_mirror": False})
        assert dl_resp.status_code == 403
        prep_resp = client.post("/api/system/update/prepare-install", json={})
        assert prep_resp.status_code == 403
    finally:
        monkeypatch.setattr(server_app, "_REMOTE_MODE_OVERRIDE", None)


def test_latest_json_supports_both_windows_inno_and_legacy_nsis(monkeypatch, tmp_path: Path):
    import os

    from bdf_studio.core.update_check import _detect_can_auto_install, _extract_release_record

    payload, sha = _make_fake_installer(32 * 1024)
    inno_record = _extract_release_record(
        {
            "version": "0.2.1",
            "tag_name": "v0.2.1",
            "assets": {
                "windows_inno": {
                    "name": "BDFStudio-Setup-x64.exe",
                    "url": "https://github.com/LiJiaHua1024/BDF-Studio/releases/download/v0.2.1/BDFStudio-Setup-x64.exe",
                    "size": len(payload),
                    "sha256": sha,
                }
            },
        }
    )
    assert inno_record["asset_name"] == "BDFStudio-Setup-x64.exe"
    assert inno_record["asset_sha256"] == sha

    if os.name == "nt":
        for mode in ("windows_inno", "windows_nsis"):
            monkeypatch.setenv("BDF_STUDIO_INSTALL_MODE", mode)
            assert _detect_can_auto_install() is True
        monkeypatch.setenv("BDF_STUDIO_INSTALL_MODE", "portable")
        assert _detect_can_auto_install() is False

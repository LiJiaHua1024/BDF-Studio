import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bdf_studio.core.models import Project, Track
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.video import import_video_clip
from tests.browser_utils import default_browser_executable, open_studio_tab
from tests.test_video_export import ffprobe_json
from tests.test_video_track_e2e import fixture_video, wait_health

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_video_export_browser_controls_and_download(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    media = data / "uploads"
    project = Project(title="Video Export E2E")
    project.add_track(Track(name="Vocal 1"))
    source = fixture_video(tmp_path / "export-source.mp4", duration=0.7, frequency=440)
    import_video_clip(project, source, media, 0)
    ProjectStore(data / "projects").save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = "8932"
    artifacts = ROOT / "artifacts" / "e2e_screenshots" / "video_export_e2e"
    artifacts.mkdir(parents=True, exist_ok=True)
    server_stdout = open(artifacts / "server.stdout.log", "w")
    server_stderr = open(artifacts / "server.stderr.log", "w")
    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=server_stdout, stderr=server_stderr)
    base = "http://127.0.0.1:8932"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1500, "height": 900}, accept_downloads=True)
            errors = []
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(f"{base}/?videoexportqa={time.time()}", wait_until="networkidle")
            open_studio_tab(page, "export")
            page.wait_for_selector(".video-export-editor", timeout=8000)

            source_text = page.locator(".video-export-editor .export-range-hint").first.inner_text()
            assert "320×180" in source_text and "MP4" in source_text
            labels = page.locator(".video-export-editor label")
            assert labels.filter(has_text="Range").count() == 1
            assert labels.filter(has_text="File Type").count() == 1
            assert labels.filter(has_text="Video Codec").count() == 1

            file_select = labels.filter(has_text="File Type").locator("select")
            video_codec_select = labels.filter(has_text="Video Codec").locator("select")
            audio_codec_select = labels.filter(has_text="Audio Codec").locator("select")
            file_select.select_option("webm")
            assert video_codec_select.input_value() == "vp9"
            assert audio_codec_select.input_value() == "opus"
            assert "file_type=webm" in page.locator(".video-export-button").get_attribute("href")
            file_select.select_option("mp4")
            assert video_codec_select.input_value() == "h264"
            assert audio_codec_select.input_value() == "aac"

            labels.filter(has_text="Resolution").locator("select").select_option("640x360")
            labels.filter(has_text="Frame Rate").locator("select").select_option("30")
            labels.filter(has_text="Video Bitrate").locator("select").select_option("4M")
            labels.filter(has_text="Audio Bitrate").locator("select").select_option("192k")
            page.locator(".video-export-copy input").check()
            href = page.locator(".video-export-button").get_attribute("href")
            for expected in ["range_mode=video", "width=640", "height=360", "frame_rate=30", "video_bitrate=4M", "audio_bitrate=192k", "use_source_codecs=true"]:
                assert expected in href

            # Return to source geometry so codec-copy fallback and default encoder path are both realistic.
            labels.filter(has_text="Resolution").locator("select").select_option("source")
            labels.filter(has_text="Frame Rate").locator("select").select_option("source")
            with page.expect_download(timeout=30000) as download_info:
                page.locator(".video-export-button").click()
            download = download_info.value
            exported = tmp_path / "browser-export.mp4"
            download.save_as(exported)
            assert exported.stat().st_size > 1000
            info = ffprobe_json(exported)
            video = next(item for item in info["streams"] if item["codec_type"] == "video")
            audio = next(item for item in info["streams"] if item["codec_type"] == "audio")
            assert video["codec_name"] == "h264"
            assert audio["codec_name"] == "aac"
            assert video["width"] == 320 and video["height"] == 180
            assert 0.6 <= float(info["format"]["duration"]) <= 0.9
            page.screenshot(path=str(artifacts / "video-export-controls.png"), full_page=False)
            (artifacts / "results.json").write_text(json.dumps({
                "downloaded_bytes": exported.stat().st_size,
                "duration": float(info["format"]["duration"]),
                "video_codec": video["codec_name"],
                "audio_codec": audio["codec_name"],
                "width": video["width"],
                "height": video["height"],
                "console_errors": errors,
            }, indent=2), encoding="utf-8")
            assert errors == []
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()

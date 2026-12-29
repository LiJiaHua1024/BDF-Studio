import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts/e2e_screenshots/fx_library_qa"


def wait_health(base: str):
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_fx_library_search_likes_recent_chains_and_persistence(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env["BDF_STUDIO_PORT"] = str(port)
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    try:
        wait_health(base)
        project = httpx.post(f"{base}/api/projects", json={"title": "FX Library QA"}, headers=loopback_auth_headers()).json()
        project_id = project["id"]
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            console_errors = []
            failed_responses = []
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
            page.on("response", lambda response: failed_responses.append(f"{response.status} {response.url}") if response.status >= 400 else None)
            page.goto(base + "?fxlibqa=1", wait_until="networkidle")
            page.wait_for_selector(".track-card")

            def open_mixer():
                if page.locator(".mixer-panel").count() == 0:
                    page.locator(".mixer-toggle").click()
                    page.wait_for_selector(".mixer-panel")

            def close_fx_drawer_if_open():
                if page.locator(".mixer-fx-drawer").count():
                    page.get_by_label("Close FX panel").click()
                    page.wait_for_selector(".mixer-fx-drawer", state="detached")

            def open_track_fx():
                open_mixer()
                head_text = page.locator(".mixer-fx-head").inner_text() if page.locator(".mixer-fx-head").count() else ""
                if page.locator(".mixer-fx-drawer").count() and "Master" in head_text:
                    close_fx_drawer_if_open()
                if page.locator(".mixer-fx-drawer").count() == 0:
                    strip = page.locator(".mixer-strip:not(.mixer-chord-strip)").first
                    strip.locator("button", has_text="FX").first.click()
                    page.wait_for_selector(".mixer-fx-drawer")

            def open_master_fx():
                open_mixer()
                head_text = page.locator(".mixer-fx-head").inner_text() if page.locator(".mixer-fx-head").count() else ""
                if page.locator(".mixer-fx-drawer").count() and "Master" not in head_text:
                    close_fx_drawer_if_open()
                if page.locator(".mixer-fx-drawer").count() == 0:
                    page.locator(".mixer-master-strip").locator("button", has_text="FX").click()
                    page.wait_for_selector(".mixer-fx-drawer")

            def open_library():
                page.get_by_label("Open FX library").click()
                page.wait_for_selector(".fx-library-modal")
                page.wait_for_selector(".fx-library-card[data-effect-key]")

            def close_library():
                page.get_by_label("Close FX library").click()
                page.wait_for_selector(".fx-library-modal", state="detached")

            def fx_names():
                return page.locator(".mixer-fx-drawer .fx-name").all_inner_texts()

            def wait_fx_names(expected):
                # Stage 4A pins the Parametric EQ insert in the unified EQ card at the top
                # of the drawer instead of rendering it as an .fx-chip/.fx-name row.
                chip_expected = [name for name in expected if name != "Parametric EQ"]
                page.wait_for_function(
                    "expected => Array.from(document.querySelectorAll('.mixer-fx-drawer .fx-name')).map(node => node.textContent).join('\\u001f') === expected.join('\\u001f')",
                    arg=chip_expected,
                    timeout=4000,
                )
                assert fx_names() == chip_expected
                if "Parametric EQ" in expected:
                    assert page.locator(".mixer-fx-drawer .fx-unified-eq-card .fx-card-power.active").count() == 1

            def save_wait():
                page.wait_for_timeout(700)

            open_track_fx()
            open_library()
            modal_box = page.locator(".fx-library-modal").bounding_box()
            assert modal_box and modal_box["x"] >= 0 and modal_box["y"] >= 0 and modal_box["x"] + modal_box["width"] <= 1400 and modal_box["y"] + modal_box["height"] <= 900
            page.wait_for_selector(".fx-library-card[data-effect-key]")
            assert page.locator(".fx-library-card[data-effect-key]").count() == 6
            assert page.locator(".fx-library-card[data-chain-id]").count() == 5
            vendor_text = page.locator(".fx-library-vendors").inner_text()
            assert "All" in vendor_text and "BDF Studio" in vendor_text and "11" in vendor_text and "FX Chain" in vendor_text and "5" in vendor_text
            page.screenshot(path=str(ARTIFACTS / "01_fx_library_all.png"))

            search = page.get_by_label("Search FX library")
            search.fill("comp")
            page.wait_for_timeout(150)
            assert page.locator(".fx-library-card[data-effect-key]").count() == 1
            assert page.locator(".fx-library-card[data-effect-key]").first.get_attribute("data-effect-key") == "vocal_compressor"
            search.fill("zzzz-no-match")
            page.wait_for_timeout(150)
            assert page.locator(".fx-library-card[data-effect-key]").count() == 0
            assert "No matching" in page.locator(".fx-library-results").inner_text()
            search.fill("")
            page.get_by_label("FX type filter").select_option(label="Dynamics")
            page.wait_for_timeout(150)
            assert page.locator(".fx-library-card[data-effect-key]").count() == 3
            page.get_by_label("FX type filter").select_option(label="All types")
            page.locator(".fx-library-tabs button", has_text="FX Chain").click()
            assert page.locator(".fx-library-card[data-effect-key]").count() == 0
            assert page.locator(".fx-library-card[data-chain-id]").count() == 5
            assert "Vocal Cleanup" in page.locator(".fx-library-results").inner_text()
            page.locator(".fx-library-tabs button", has_text="All").click()

            page.locator('.fx-library-card[data-effect-key="eq3"] .fx-like').click()
            page.locator('.fx-library-card[data-effect-key="studio_reverb"] .fx-like').click()
            page.wait_for_selector('.fx-library-card[data-effect-key="eq3"] .fx-like.active')
            page.wait_for_selector('.fx-library-card[data-effect-key="studio_reverb"] .fx-like.active')
            page.locator(".fx-library-tabs button", has_text="Likes").click()
            assert sorted(page.locator(".fx-library-card[data-effect-key]").evaluate_all("nodes => nodes.map(n => n.dataset.effectKey)")) == ["eq3", "studio_reverb"]
            page.screenshot(path=str(ARTIFACTS / "02_likes_filter.png"))
            page.locator(".fx-library-tabs button", has_text="All").click()
            close_library()

            def insert_effect(key):
                open_library()
                page.locator(f'.fx-library-card[data-effect-key="{key}"] .fx-card-main').click()
                page.wait_for_selector(".fx-library-modal", state="detached")

            insert_effect("master_limiter")
            page.wait_for_timeout(250)
            insert_effect("vocal_deesser")
            page.wait_for_timeout(250)
            wait_fx_names(["Peak Limiter", "De-Esser"])
            open_library()
            page.locator(".fx-library-tabs button", has_text="Recent").click()
            assert page.locator(".fx-library-card[data-effect-key]").first.get_attribute("data-effect-key") == "vocal_deesser"
            page.screenshot(path=str(ARTIFACTS / "03_recent_order.png"))
            close_library()

            open_library()
            page.locator(".fx-library-tabs button", has_text="FX Chain").click()
            page.locator('.fx-library-card[data-chain-id="bdf_vocal_cleanup"] .fx-card-main').click()
            page.wait_for_selector(".fx-library-modal", state="detached")
            page.wait_for_timeout(250)
            wait_fx_names(["Peak Limiter", "De-Esser", "De-Esser", "Vocal Comp", "Parametric EQ"])
            page.screenshot(path=str(ARTIFACTS / "04_premade_chain_applied.png"))

            page.keyboard.press("Control+z")
            page.wait_for_timeout(350)
            wait_fx_names(["Peak Limiter", "De-Esser"])
            page.keyboard.press("Control+y")
            page.wait_for_timeout(350)
            wait_fx_names(["Peak Limiter", "De-Esser", "De-Esser", "Vocal Comp", "Parametric EQ"])
            save_wait()
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".track-card")
            open_track_fx()
            wait_fx_names(["Peak Limiter", "De-Esser", "De-Esser", "Vocal Comp", "Parametric EQ"])
            open_library()
            assert page.locator('.fx-library-card[data-effect-key="eq3"] .fx-like.active').count() == 1
            close_library()

            open_master_fx()
            open_library()
            page.locator(".fx-library-tabs button", has_text="FX Chain").click()
            page.locator('.fx-library-card[data-chain-id="bdf_vocal_cleanup"] .fx-card-main').click()
            page.wait_for_selector(".fx-library-modal", state="detached")
            page.wait_for_timeout(250)
            wait_fx_names(["De-Esser", "Vocal Comp", "Parametric EQ"])
            save_wait()
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            track_ids = [effect["id"] for effect in saved["tracks"][0]["effects"]]
            master_ids = [effect["id"] for effect in saved["master_effects"]]
            assert len(track_ids) == 5 and len(master_ids) == 3 and not set(track_ids) & set(master_ids)

            page.locator(".fx-chip").first.locator("button", has_text="Byp").click()
            save_wait()
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            assert saved["master_effects"][0]["bypassed"] is True
            assert saved["tracks"][0]["effects"][0]["bypassed"] is False
            page.locator(".fx-chip").first.locator("button", has_text="Byp").click()
            save_wait()

            # Save the first two master inserts as a user chain through the chip context menu.
            first = page.locator(".fx-chip").nth(0)
            second = page.locator(".fx-chip").nth(1)
            first.click()
            page.keyboard.down("Control")
            second.click()
            page.keyboard.up("Control")
            assert page.locator(".fx-chip.selected").count() == 2
            first.click(button="right")
            page.locator(".fx-chip-menu button", has_text="Save FX Chain").click()
            page.wait_for_selector(".fx-save-dialog")
            page.locator(".fx-save-actions button", has_text="Save Chain").click()
            assert "Name the FX chain" in page.locator(".fx-save-dialog").inner_text()
            page.get_by_label("FX chain name").fill("QA Chain")
            page.screenshot(path=str(ARTIFACTS / "05_save_fx_chain_dialog.png"))
            page.locator(".fx-save-actions button", has_text="Save Chain").click()
            page.wait_for_selector(".fx-save-dialog", state="detached")
            library = httpx.get(f"{base}/api/fx-library", headers=loopback_auth_headers()).json()
            user_chain = next(item for item in library["chains"] if item["name"] == "QA Chain")
            assert [effect["type"] for effect in user_chain["effects"]] == ["vocal_deesser", "vocal_compressor"]

            # Apply the user chain to the track; it appends ordered deep copies with fresh ids.
            open_track_fx()
            open_library()
            page.locator(".fx-library-tabs button", has_text="FX Chain").click()
            page.locator('.fx-library-card[data-chain-id="' + user_chain["id"] + '"] .fx-card-main').click()
            page.wait_for_selector(".fx-library-modal", state="detached")
            page.wait_for_timeout(250)
            wait_fx_names(["Peak Limiter", "De-Esser", "De-Esser", "Vocal Comp", "Parametric EQ", "De-Esser", "Vocal Comp"])
            save_wait()
            saved = httpx.get(f"{base}/api/projects/{project_id}", headers=loopback_auth_headers()).json()
            assert len(saved["tracks"][0]["effects"]) == 7
            assert saved["tracks"][0]["effects"][-2]["id"] not in {item["id"] for item in user_chain["effects"]}
            assert saved["master_effects"]

            # Rename persists across reload; two-step delete removes only the preset, not applied effects.
            open_library()
            page.locator(".fx-library-tabs button", has_text="FX Chain").click()
            card = page.locator('.fx-library-card[data-chain-id="' + user_chain["id"] + '"]')
            card.locator("button", has_text="Rename").click()
            page.get_by_label("Rename FX chain").fill("Renamed QA Chain")
            page.locator(".fx-chain-rename button", has_text="Save").click()
            page.wait_for_timeout(600)
            assert "Renamed QA Chain" in page.locator(".fx-library-results").inner_text()
            page.screenshot(path=str(ARTIFACTS / "06_user_chain_library.png"))
            close_library()
            page.reload(wait_until="networkidle")
            open_track_fx()
            open_library()
            page.locator(".fx-library-tabs button", has_text="FX Chain").click()
            assert "Renamed QA Chain" in page.locator(".fx-library-results").inner_text()
            card = page.locator('.fx-library-card[data-chain-id="' + user_chain["id"] + '"]')
            card.locator("button", has_text="Delete").click()
            card.locator("button", has_text="Confirm").click()
            page.wait_for_timeout(600)
            assert "Renamed QA Chain" not in page.locator(".fx-library-results").inner_text()
            close_library()
            wait_fx_names(["Peak Limiter", "De-Esser", "De-Esser", "Vocal Comp", "Parametric EQ", "De-Esser", "Vocal Comp"])
            library = httpx.get(f"{base}/api/fx-library", headers=loopback_auth_headers()).json()
            assert all(item["id"] != user_chain["id"] for item in library["chains"])

            # Narrow layout remains inside its viewport without horizontal overflow.
            page.set_viewport_size({"width": 980, "height": 760})
            page.wait_for_timeout(250)
            open_library()
            narrow_box = page.locator(".fx-library-modal").bounding_box()
            assert narrow_box and narrow_box["x"] >= 0 and narrow_box["x"] + narrow_box["width"] <= 980
            overflow = page.evaluate("""() => {
              const modal = document.querySelector('.fx-library-modal')
              const results = document.querySelector('.fx-library-results')
              return { modal: [modal.clientWidth, modal.scrollWidth], results: [results.clientWidth, results.scrollWidth] }
            }""")
            assert overflow["modal"][0] == overflow["modal"][1]
            assert overflow["results"][0] == overflow["results"][1]
            page.screenshot(path=str(ARTIFACTS / "07_narrow_layout.png"))
            close_library()

            assert console_errors == []
            assert failed_responses == []
            (ARTIFACTS / "results.json").write_text(json.dumps({
                "passed": True,
                "project_id": project_id,
                "track_effect_count": 7,
                "master_effect_count": len(saved["master_effects"]),
                "console_errors": console_errors,
                "failed_responses": failed_responses,
            }, indent=2), encoding="utf-8")
            browser.close()
    finally:
        server.kill()
        server.wait(timeout=5)

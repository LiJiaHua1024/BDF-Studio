import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import AudioClip, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers
from tests.test_audio_file_drag_import import write_wav

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts" / "e2e_screenshots" / "bus_routing_qa"
PORT = 8917

# Vertical strip meters (Stage 4A) fill with clip-path inset(N% 0 0 0), where 100% is silent;
# horizontal meters still use scaleX. Both map to a 0..1 level.
METER_LEVELS_JS = """nodes => nodes.map(node => {
  const transform = node.style.transform || ''
  const scale = transform.match(/scaleX\\(([^)]*)\\)/)
  if (scale) return Number(scale[1]) || 0
  const inset = (node.style.clipPath || '').match(/inset\\(\\s*([\\d.]+)%/)
  if (inset) return 1 - Number(inset[1]) / 100
  return 0
})"""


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
def test_bus_routing_mixer_playback_popup_and_chinese_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    media = write_wav(data / "uploads" / "lead-tone.wav", 2.0, 220.0)
    project = Project(title="M3.1 Bus Routing QA", bpm=120, ppq=480)
    lead = project.add_track(Track(name="Lead", type=TrackType.AUDIO, volume=1.0))
    lead.clips.append(AudioClip(path=str(media), start_ticks=0, duration_ticks=1920, label="lead-tone"))
    ProjectStore(data / "projects").save(project)

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(PORT)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{PORT}"
    errors: list[str] = []

    def attach_error_probes(page, label: str):
        page.on("console", lambda message: errors.append(f"{label} console: {message.text}") if message.type == "error" else None)
        page.on(
            "requestfailed",
            lambda request: errors.append(f"{label} request failed: {request.url}")
            if "ERR_ABORTED" not in str(request.failure or "").upper() and "/api/events" not in request.url
            else None,
        )

    def saved_project():
        return httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()

    def wait_saved(predicate, description: str, timeout: float = 6.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                last = saved_project()
                if predicate(last):
                    return last
            except Exception:
                pass
            time.sleep(0.12)
        raise AssertionError(f"project did not satisfy {description}; last={last}")

    def open_mixer(page):
        page.wait_for_selector(".arrangement-view canvas", timeout=6000)
        if page.locator(".mixer-panel").count() == 0:
            page.get_by_label("Toggle mixer", exact=True).click()
        page.wait_for_selector(".mixer-panel", timeout=4000)

    def close_routing_panel(page):
        close = page.get_by_label("Close routing panel", exact=True)
        if close.count():
            close.click()
            page.wait_for_selector(".routing-drawer", state="detached", timeout=3000)

    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
            page = context.new_page()
            attach_error_probes(page, "main")
            page.goto(base + "/?qa=m31-bus-routing", wait_until="networkidle")
            open_mixer(page)

            # Create and rename a real mixer-only bus; both the DOM and the durable
            # project document must agree before the test proceeds.
            page.get_by_label("Add mixer bus", exact=True).click()
            page.wait_for_selector(".mixer-bus-strip", timeout=4000)
            saved = wait_saved(lambda item: len(item.get("buses", [])) == 1, "one created bus")
            bus1 = saved["buses"][0]
            assert bus1["type"] == "bus"
            assert bus1["output_target"] == "master"

            bus1_name = page.locator(".mixer-bus-name-input").first
            bus1_name.click()
            bus1_name.fill("Reverb Bus")
            bus1_name.press("Enter")
            wait_saved(lambda item: item["buses"][0]["name"] == "Reverb Bus", "renamed first bus")
            assert bus1_name.input_value() == "Reverb Bus"

            page.get_by_label("Add mixer bus", exact=True).click()
            page.wait_for_function("document.querySelectorAll('.mixer-bus-strip').length === 2", timeout=4000)
            saved = wait_saved(lambda item: len(item.get("buses", [])) == 2, "two created buses")
            bus2 = saved["buses"][1]

            # Build a nested bus chain. The reverse edge is then a real cycle choice
            # and must be disabled rather than merely rejected after the fact.
            page.get_by_label("Reverb Bus output routing", exact=True).click()
            page.locator('select[aria-label="Reverb Bus output target"]').select_option(bus2["id"])
            wait_saved(lambda item: item["buses"][0]["output_target"] == bus2["id"], "nested bus output")
            close_routing_panel(page)

            page.get_by_label("Bus 2 output routing", exact=True).click()
            reverse_option = page.locator(f'select[aria-label="Bus 2 output target"] option[value="{bus1["id"]}"]')
            assert reverse_option.evaluate("option => option.disabled") is True
            self_send_option = page.locator(f'select[aria-label="Add send target for Bus 2"] option[value="{bus2["id"]}"]')
            assert self_send_option.evaluate("option => option.disabled") is True
            cyclic_send_option = page.locator(f'select[aria-label="Add send target for Bus 2"] option[value="{bus1["id"]}"]')
            assert cyclic_send_option.evaluate("option => option.disabled") is True
            close_routing_panel(page)

            # Route the source track into the upstream bus, add a parallel post-fader
            # send to the downstream bus, then adjust that send through the rotary knob.
            page.get_by_label("Lead output routing", exact=True).click()
            page.locator('select[aria-label="Lead output target"]').select_option(bus1["id"])
            wait_saved(lambda item: item["tracks"][0]["output_target"] == bus1["id"], "track routed to first bus")
            page.locator('select[aria-label="Add send target for Lead"]').select_option(bus2["id"])
            page.wait_for_selector(".send-row", timeout=3000)
            wait_saved(lambda item: len(item["tracks"][0].get("sends", [])) == 1, "one track send")
            duplicate_send_option = page.locator(f'select[aria-label="Add send target for Lead"] option[value="{bus2["id"]}"]')
            assert duplicate_send_option.evaluate("option => option.disabled") is True

            knob = page.locator(".send-row .bdf-knob").first
            box = knob.bounding_box()
            assert box
            cx = box["x"] + box["width"] / 2
            cy = box["y"] + box["height"] / 2
            page.mouse.move(cx, cy)
            page.mouse.down()
            for step in range(1, 9):
                page.mouse.move(cx, cy - step * 4)
            page.mouse.up()
            saved = wait_saved(
                lambda item: item["tracks"][0].get("sends") and item["tracks"][0]["sends"][0]["level"] > 0.55,
                "rotary-adjusted send level",
            )
            adjusted_send_level = float(saved["tracks"][0]["sends"][0]["level"])
            assert 0.55 < adjusted_send_level <= 2.0
            close_routing_panel(page)

            # Bus insert editing reuses the real effect editor rather than a mock:
            # add reverb and change its preset, verifying the durable project state.
            page.get_by_label("Reverb Bus bus insert effects", exact=True).click()
            page.wait_for_selector(".mixer-fx-drawer", timeout=3000)
            # Stage 4A dropped the "Add Studio Reverb" title; the VERB badge adds the reverb insert.
            page.locator(".mixer-fx-drawer .fx-verb-row .fx-basic-badge", has_text="VERB").click()
            wait_saved(
                lambda item: any(effect.get("type") == "studio_reverb" for effect in item["buses"][0].get("effects", [])),
                "bus reverb insert",
            )
            page.get_by_label("next basic reverb preset", exact=True).click()
            wait_saved(
                lambda item: item["buses"][0]["effects"][0].get("studio_reverb", {}).get("preset") == "hall",
                "bus reverb preset edit",
            )
            page.get_by_title("Insert Peak Limiter", exact=True).click()
            wait_saved(
                lambda item: any(effect.get("type") == "master_limiter" for effect in item["buses"][0].get("effects", [])),
                "bus limiter insert",
            )
            page.get_by_label("Close FX panel", exact=True).click()

            # Reloading the production bundle must preserve the bus graph, send level,
            # routing targets, and bus insert chain exactly.
            page.reload(wait_until="networkidle")
            open_mixer(page)
            page.wait_for_function("document.querySelectorAll('.mixer-bus-strip').length === 2", timeout=4000)
            saved = saved_project()
            assert [bus["name"] for bus in saved["buses"]] == ["Reverb Bus", "Bus 2"]
            assert saved["buses"][0]["output_target"] == bus2["id"]
            assert saved["tracks"][0]["output_target"] == bus1["id"]
            assert saved["tracks"][0]["sends"][0]["target_bus_id"] == bus2["id"]
            assert float(saved["tracks"][0]["sends"][0]["level"]) == pytest.approx(adjusted_send_level)
            assert saved["buses"][0]["effects"][0]["type"] == "studio_reverb"

            # WebAudio playback starts through the routed graph; the bus analyser is
            # observed through the real mixer meter instead of inferring success from
            # the absence of exceptions alone.
            page.get_by_label("Play", exact=True).click()
            page.wait_for_selector('button[aria-label="Pause"]', timeout=5000)
            deadline = time.time() + 4
            metered_buses: set[str] = set()
            while time.time() < deadline and len(metered_buses) < 2:
                for meter_bus in (bus1, bus2):
                    transforms = page.locator(f'.mixer-bus-strip[data-bus-id="{meter_bus["id"]}"] .level-meter-fill').evaluate_all(
                        METER_LEVELS_JS
                    )
                    if any(level > 0.01 for level in transforms):
                        metered_buses.add(meter_bus["id"])
                if len(metered_buses) < 2:
                    page.wait_for_timeout(150)
            assert metered_buses == {bus1["id"], bus2["id"]}, f"nested bus meters did not both observe routed playback signal: {metered_buses}"

            # Mixer/bus fields participate in the playback snapshot: muting and
            # unmuting a bus during playback rebuilds the WebAudio DAG without dropping
            # transport or surfacing console errors.
            page.get_by_label("Reverb Bus mute", exact=True).click()
            wait_saved(lambda item: item["buses"][0]["mute"] is True, "live bus mute rebuild")
            page.wait_for_timeout(450)
            assert page.locator('button[aria-label="Pause"]').count() == 1
            page.get_by_label("Reverb Bus mute", exact=True).click()
            wait_saved(lambda item: item["buses"][0]["mute"] is False, "live bus unmute rebuild")
            page.wait_for_timeout(300)
            assert page.locator('button[aria-label="Pause"]').count() == 1
            page.get_by_label("Pause", exact=True).click()
            page.wait_for_selector('button[aria-label="Play"]', timeout=4000)

            # A routing edit is undoable and redoable as a project mutation, not only
            # as transient mixer state. Finish back on the routed graph for cleanup checks.
            undo_button = page.locator('[data-testid="undo-button"]')
            depth_before = int(undo_button.get_attribute("data-undo-depth") or "0")
            page.get_by_label("Lead output routing", exact=True).click()
            page.locator('select[aria-label="Lead output target"]').select_option("master")
            wait_saved(lambda item: item["tracks"][0]["output_target"] == "master", "track output edit before undo")
            depth_after_edit = int(undo_button.get_attribute("data-undo-depth") or "0")
            assert depth_after_edit > depth_before
            close_routing_panel(page)
            page.get_by_label("Undo", exact=True).click()
            wait_saved(lambda item: item["tracks"][0]["output_target"] == bus1["id"], "undo routing edit")
            page.get_by_label("Redo", exact=True).click()
            wait_saved(lambda item: item["tracks"][0]["output_target"] == "master", "redo routing edit")
            page.get_by_label("Undo", exact=True).click()
            wait_saved(lambda item: item["tracks"][0]["output_target"] == bus1["id"], "restore routed graph after redo check")

            # A zero-valued bus send is a legitimate parked state, but raising it into
            # an active bus cycle must be refused locally with an explicit warning and
            # must not write the cyclic level into the durable project.
            page.get_by_label("Reverb Bus output routing", exact=True).click()
            page.locator('select[aria-label="Add send target for Reverb Bus"]').select_option(bus2["id"])
            wait_saved(lambda item: len(item["buses"][0].get("sends", [])) == 1, "temporary bus send")
            bus_send_knob = page.locator(".send-row .bdf-knob").first
            send_box = bus_send_knob.bounding_box()
            assert send_box
            send_cx = send_box["x"] + send_box["width"] / 2
            send_cy = send_box["y"] + send_box["height"] / 2
            page.mouse.move(send_cx, send_cy)
            page.mouse.down()
            for step in range(1, 9):
                page.mouse.move(send_cx, send_cy + step * 10)
            page.mouse.up()
            wait_saved(lambda item: item["buses"][0].get("sends") and float(item["buses"][0]["sends"][0]["level"]) == 0, "parked zero bus send")
            page.locator('select[aria-label="Reverb Bus output target"]').select_option("master")
            wait_saved(lambda item: item["buses"][0]["output_target"] == "master", "temporary flat bus output")
            close_routing_panel(page)

            page.get_by_label("Bus 2 output routing", exact=True).click()
            page.locator('select[aria-label="Bus 2 output target"]').select_option(bus1["id"])
            wait_saved(lambda item: item["buses"][1]["output_target"] == bus1["id"], "downstream bus temporarily routed upstream")
            close_routing_panel(page)

            page.get_by_label("Reverb Bus output routing", exact=True).click()
            bus_send_knob = page.locator(".send-row .bdf-knob").first
            send_box = bus_send_knob.bounding_box()
            assert send_box
            send_cx = send_box["x"] + send_box["width"] / 2
            send_cy = send_box["y"] + send_box["height"] / 2
            page.mouse.move(send_cx, send_cy)
            page.mouse.down()
            page.mouse.move(send_cx, send_cy - 8)
            page.mouse.up()
            page.wait_for_selector(".routing-cycle-warning", timeout=2500)
            assert "would activate a bus routing cycle" in page.locator(".routing-cycle-warning").inner_text()
            page.wait_for_timeout(450)
            assert float(saved_project()["buses"][0]["sends"][0]["level"]) == 0
            close_routing_panel(page)

            # Restore the original nested graph before the destructive-delete checks.
            page.get_by_label("Bus 2 output routing", exact=True).click()
            page.locator('select[aria-label="Bus 2 output target"]').select_option("master")
            wait_saved(lambda item: item["buses"][1]["output_target"] == "master", "restore downstream bus output")
            close_routing_panel(page)
            page.get_by_label("Reverb Bus output routing", exact=True).click()
            page.get_by_label("Remove send to Bus 2", exact=True).click()
            wait_saved(lambda item: item["buses"][0].get("sends", []) == [], "remove temporary bus send")
            page.locator('select[aria-label="Reverb Bus output target"]').select_option(bus2["id"])
            wait_saved(lambda item: item["buses"][0]["output_target"] == bus2["id"], "restore nested bus output")
            close_routing_panel(page)

            # Two-step deletion removes dependent references atomically in the saved
            # project; undo restores the deleted bus together with those references.
            page.get_by_label("Delete bus Bus 2", exact=True).click()
            page.get_by_label("Confirm delete bus Bus 2", exact=True).click()
            saved = wait_saved(lambda item: len(item.get("buses", [])) == 1, "two-step bus deletion")
            assert saved["buses"][0]["output_target"] == "master"
            assert saved["tracks"][0].get("sends", []) == []
            page.get_by_label("Undo", exact=True).click()
            saved = wait_saved(lambda item: len(item.get("buses", [])) == 2, "undo bus deletion")
            assert saved["buses"][0]["output_target"] == bus2["id"]
            assert saved["tracks"][0]["sends"][0]["target_bus_id"] == bus2["id"]

            # The popped-out Mixer uses the same callbacks/project document. Create and
            # delete a temporary bus there so this is behavioral rather than a DOM snapshot.
            with context.expect_page(timeout=6000) as popup_info:
                page.get_by_label("Pop out Mixer window", exact=True).click()
            popup = popup_info.value
            attach_error_probes(popup, "popup")
            popup.wait_for_load_state("domcontentloaded")
            popup.wait_for_selector(".mixer-panel.is-subwindow", timeout=6000)
            popup.wait_for_function("document.querySelectorAll('.mixer-bus-strip').length === 2", timeout=5000)
            popup.get_by_label("Add mixer bus", exact=True).click()
            saved = wait_saved(lambda item: len(item.get("buses", [])) == 3, "popup-created bus")
            bus3 = saved["buses"][2]
            popup.wait_for_function("document.querySelectorAll('.mixer-bus-strip').length === 3", timeout=5000)
            popup.get_by_label("Undo", exact=True).click()
            wait_saved(lambda item: len(item.get("buses", [])) == 2 and all(bus["id"] != bus3["id"] for bus in item["buses"]), "popup undo bus creation")
            popup.wait_for_function("document.querySelectorAll('.mixer-bus-strip').length === 2", timeout=5000)
            popup.keyboard.press("Control+y")
            wait_saved(lambda item: len(item.get("buses", [])) == 3 and item["buses"][2]["id"] == bus3["id"], "popup redo bus creation")
            popup.wait_for_function("document.querySelectorAll('.mixer-bus-strip').length === 3", timeout=5000)
            popup.get_by_label("Delete bus Bus 3", exact=True).click()
            popup.get_by_label("Confirm delete bus Bus 3", exact=True).click()
            wait_saved(lambda item: len(item.get("buses", [])) == 2 and all(bus["id"] != bus3["id"] for bus in item["buses"]), "popup-deleted bus")

            # The popped-out mixer does not own the WebAudio engine, but it must still
            # expose real mirrored bus meters rather than omitting the meter surface.
            page.get_by_label("Back to start", exact=True).click()
            page.wait_for_timeout(120)
            page.get_by_label("Play", exact=True).click()
            page.wait_for_selector('button[aria-label="Pause"]', timeout=5000)
            deadline = time.time() + 4
            popup_metered = False
            while time.time() < deadline and not popup_metered:
                transforms = popup.locator(f'.mixer-bus-strip[data-bus-id="{bus1["id"]}"] .level-meter-fill').evaluate_all(
                    METER_LEVELS_JS
                )
                popup_metered = any(level > 0.01 for level in transforms)
                if not popup_metered:
                    popup.wait_for_timeout(150)
            assert popup_metered, "popped-out mixer bus meter did not mirror live playback"
            page.get_by_label("Pause", exact=True).click()
            page.wait_for_selector('button[aria-label="Play"]', timeout=4000)
            popup.close()

            # Chinese copy is real localized copy in the same routing surface, with the
            # compact bus dock remaining inside its horizontal bounds.
            page.evaluate("window.localStorage.setItem('bdf_studio_ui_locale', 'zh-CN')")
            zh = context.new_page()
            attach_error_probes(zh, "zh")
            zh.goto(base + "/?qa=m31-bus-routing-zh", wait_until="networkidle")
            zh.wait_for_selector(".arrangement-view canvas", timeout=6000)
            if zh.locator(".mixer-panel").count() == 0:
                zh.get_by_label("切换混音台", exact=True).click()
            zh.wait_for_selector(".mixer-panel", timeout=4000)
            assert zh.get_by_label("添加总线", exact=True).count() == 1
            zh.get_by_label("Lead 输出路由", exact=True).click()
            zh.wait_for_selector(".routing-drawer", timeout=3000)
            routing_text = zh.locator(".routing-drawer").inner_text()
            assert "发送" in routing_text
            assert "推子后" in routing_text
            assert "叠加式立体声分支" in routing_text
            assert "Pre-fader" not in routing_text
            bus_dock_metrics = zh.locator(".mixer-bus-dock").evaluate(
                "el => ({ scrollWidth: el.scrollWidth, clientWidth: el.clientWidth, inputWidth: Math.round(el.querySelector('.mixer-bus-name-input')?.getBoundingClientRect().width || 0), stripWidth: Math.round(el.querySelector('.mixer-bus-strip')?.getBoundingClientRect().width || 0) })"
            )
            assert bus_dock_metrics["scrollWidth"] <= bus_dock_metrics["clientWidth"] + 1
            # Stage 4A mixer console uses 96px bus strips; the name field stays compact
            # inside its strip rather than collapsing or spilling past the strip edges.
            assert 30 <= bus_dock_metrics["inputWidth"] <= bus_dock_metrics["stripWidth"] - 8
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            zh.screenshot(path=str(ARTIFACTS / "zh-bus-routing.png"), full_page=False)
            zh.close()

            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)

    assert errors == [], "browser console/network errors:\n" + "\n".join(errors)

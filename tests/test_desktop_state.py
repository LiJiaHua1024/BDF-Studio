import json
import threading
import time
from unittest.mock import patch

from bdf_studio.core.desktop_state import (
    DesktopStateStore,
    desktop_state_path,
    load_desktop_state,
    normalize_screens,
    rectangle_has_usable_visibility,
    resolve_window_geometry,
)

PRIMARY = {"x": 0, "y": 0, "width": 1920, "height": 1080}
LEFT_MONITOR = {"x": -1280, "y": -120, "width": 1280, "height": 1024}
SCREENS = [PRIMARY, LEFT_MONITOR]


def test_desktop_state_path_uses_configured_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path / "数据"))
    assert desktop_state_path() == tmp_path / "数据" / "desktop_state.json"


def test_state_store_atomic_roundtrip_unicode_and_schema_normalization(tmp_path):
    path = tmp_path / "desktop_state.json"
    store = DesktopStateStore(path, debounce_seconds=0)
    store.record_window_geometry(
        "main", {"x": 120, "y": 80, "width": 1440, "height": 900, "maximized": True}
    )
    store.record_window_geometry("mixer", {"x": -1000, "y": 30, "width": 980, "height": 560})
    store.record_subwindow_open("mixer", True, project_id="工程-ümlaut")
    store.set_restore_subwindows(False)
    store.flush()

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert payload["restore_subwindows"] is False
    assert payload["main"] == {"x": 120, "y": 80, "width": 1440, "height": 900, "maximized": True}
    assert payload["subwindows"]["mixer"]["open"] is True
    assert payload["subwindows"]["mixer"]["project_id"] == "工程-ümlaut"

    loaded = DesktopStateStore(path, debounce_seconds=0)
    assert loaded.restore_subwindows_enabled() is False
    assert loaded.window_state("main")["width"] == 1440
    assert loaded.open_subwindows()["mixer"]["project_id"] == "工程-ümlaut"

    assert not path.with_suffix(".tmp").exists()


def test_state_store_debounce_coalesces_until_flush(tmp_path):
    path = tmp_path / "desktop_state.json"
    store = DesktopStateStore(path, debounce_seconds=60)
    store.record_window_geometry("main", {"x": 1, "y": 2, "width": 3, "height": 4})
    assert not path.exists()
    store.record_window_geometry("main", {"x": 5, "y": 6, "width": 700, "height": 500})
    assert not path.exists()
    store.flush()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["main"] == {"x": 5, "y": 6, "width": 700, "height": 500}


def test_state_store_debounce_timer_writes_without_shutdown_flush(tmp_path):
    path = tmp_path / "desktop_state.json"
    store = DesktopStateStore(path, debounce_seconds=0.03)
    store.record_window_geometry("main", {"x": 11, "y": 12, "width": 700, "height": 500})
    deadline = time.time() + 2
    while time.time() < deadline and not path.exists():
        time.sleep(0.01)
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["main"]["x"] == 11
    store.flush()


def test_state_store_write_failure_remains_dirty_until_flush_retry(tmp_path):
    path = tmp_path / "desktop_state.json"
    store = DesktopStateStore(path, debounce_seconds=0)
    with patch("bdf_studio.core.desktop_state.atomic_write_text", side_effect=OSError("locked")):
        store.record_window_geometry("main", {"x": 1, "y": 2, "width": 700, "height": 500})
    assert not path.exists()
    store.flush()
    assert json.loads(path.read_text(encoding="utf-8"))["main"]["x"] == 1


def test_state_store_flush_waits_for_timer_write_already_in_flight(tmp_path, monkeypatch):
    path = tmp_path / "desktop_state.json"
    store = DesktopStateStore(path, debounce_seconds=0.02)
    import bdf_studio.core.desktop_state as desktop_state_module

    real_write = desktop_state_module.atomic_write_text
    write_started = threading.Event()
    release_write = threading.Event()

    def slow_write(target, content):
        write_started.set()
        assert release_write.wait(2)
        return real_write(target, content)

    monkeypatch.setattr(desktop_state_module, "atomic_write_text", slow_write)
    store.record_window_geometry("main", {"x": 21, "y": 22, "width": 700, "height": 500})
    assert write_started.wait(2)

    flush_done = threading.Event()
    flush_thread = threading.Thread(target=lambda: (store.flush(), flush_done.set()), daemon=True)
    flush_thread.start()
    time.sleep(0.05)
    assert not flush_done.is_set()

    release_write.set()
    flush_thread.join(2)
    assert flush_done.is_set()
    assert json.loads(path.read_text(encoding="utf-8"))["main"]["x"] == 21


def test_corrupt_and_invalid_state_files_fall_back_without_raising(tmp_path):
    path = tmp_path / "desktop_state.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_desktop_state(path)["restore_subwindows"] is True

    path.write_text(
        json.dumps(
            {
                "version": 99,
                "restore_subwindows": False,
                "main": {"x": "bad", "y": float("nan"), "width": -4, "height": 800},
                "subwindows": {
                    "mixer": {"x": 10, "y": 20, "width": 300.2, "height": 200.8, "open": 1},
                    "unknown": {"x": 1},
                },
            }
        ),
        encoding="utf-8",
    )
    state = load_desktop_state(path)
    assert state["restore_subwindows"] is False
    assert state["main"] == {"height": 800}
    assert state["subwindows"] == {
        "mixer": {"x": 10, "y": 20, "width": 300, "height": 201, "open": True}
    }


def test_screen_normalization_accepts_objects_and_rejects_bad_rectangles():
    class Screen:
        x = -1280
        y = -120
        width = 1280
        height = 1024

    assert normalize_screens([Screen(), {"x": 0, "y": 0, "width": 0, "height": 10}, None]) == [
        {"x": -1280, "y": -120, "width": 1280, "height": 1024}
    ]


def test_resolve_geometry_preserves_valid_negative_multimonitor_position():
    saved = {"x": -1200, "y": -80, "width": 980, "height": 560}
    resolved = resolve_window_geometry(
        saved, SCREENS, default_width=980, default_height=560, min_width=420, min_height=280
    )
    assert resolved == {"x": -1200, "y": -80, "width": 980, "height": 560, "maximized": False}


def test_resolve_geometry_centers_offscreen_or_ungrabbable_windows():
    offscreen = resolve_window_geometry(
        {"x": 5000, "y": 5000, "width": 1440, "height": 900},
        SCREENS,
        default_width=1440,
        default_height=900,
        min_width=1060,
        min_height=720,
    )
    assert (offscreen["x"], offscreen["y"]) == (240, 90)

    strip_hidden = resolve_window_geometry(
        {"x": 100, "y": -890, "width": 1440, "height": 900},
        SCREENS,
        default_width=1440,
        default_height=900,
        min_width=1060,
        min_height=720,
    )
    assert (strip_hidden["x"], strip_hidden["y"]) == (240, 90)


def test_rectangle_visibility_requires_body_and_top_strip_overlap():
    assert rectangle_has_usable_visibility(-1200, -80, 980, 560, SCREENS) is True
    assert rectangle_has_usable_visibility(100, -890, 1440, 900, SCREENS) is False
    assert rectangle_has_usable_visibility(5000, 100, 1440, 900, SCREENS) is False


def test_resolve_geometry_sanitizes_dimensions_and_preserves_maximized_restore_rect():
    resolved = resolve_window_geometry(
        {"x": 40, "y": 50, "width": 10, "height": 99999, "maximized": True},
        SCREENS,
        default_width=1440,
        default_height=900,
        min_width=1060,
        min_height=720,
    )
    assert resolved["width"] == 1060
    assert resolved["height"] == 20000
    assert resolved["maximized"] is True
    assert resolved["x"] == 40
    assert resolved["y"] == 50

    empty = resolve_window_geometry(
        None, SCREENS, default_width=1440, default_height=900, min_width=1060, min_height=720
    )
    assert empty == {"x": None, "y": None, "width": 1440, "height": 900, "maximized": False}

    no_screens = resolve_window_geometry(
        {"x": 300, "y": 200, "width": 1440, "height": 900},
        [],
        default_width=1440,
        default_height=900,
        min_width=1060,
        min_height=720,
    )
    assert (no_screens["x"], no_screens["y"]) == (300, 200)


def test_rectangle_visibility_requires_body_and_strip_on_same_screen():
    disjoint_screens = [
        {"x": 0, "y": 0, "width": 500, "height": 30},
        {"x": 0, "y": 50, "width": 500, "height": 500},
    ]
    assert rectangle_has_usable_visibility(100, 0, 200, 200, disjoint_screens) is False
    assert rectangle_has_usable_visibility(100, 60, 200, 200, disjoint_screens) is True


def test_normalize_parses_string_booleans_accurately(tmp_path):
    path = tmp_path / "desktop_state.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "restore_subwindows": "false",
                "main": {"maximized": "false", "open": "0"},
                "subwindows": {
                    "mixer": {"maximized": "TRUE", "open": "false"},
                    "video": {"open": "no"},
                    "jobs": {"open": "on"},
                    "setup": {"open": "off"},
                },
            }
        ),
        encoding="utf-8",
    )
    state = load_desktop_state(path)
    assert state["restore_subwindows"] is False
    assert state["main"] == {"maximized": False, "open": False}
    assert state["subwindows"]["mixer"] == {"maximized": True, "open": False}
    assert state["subwindows"]["video"] == {"open": False}
    assert state["subwindows"]["jobs"] == {"open": True}
    assert state["subwindows"]["setup"] == {"open": False}

    resolved = resolve_window_geometry(
        {"x": 100, "y": 100, "width": 800, "height": 600, "maximized": "false"},
        SCREENS,
        default_width=800,
        default_height=600,
    )
    assert resolved["maximized"] is False


def test_normalize_preserves_and_clamps_zoom_when_present(tmp_path):
    path = tmp_path / "desktop_state.json"
    path.write_text(json.dumps({"version": 1, "zoom": 1.25}), encoding="utf-8")
    assert load_desktop_state(path)["zoom"] == 1.25

    path.write_text(json.dumps({"version": 1, "zoom": 4.0}), encoding="utf-8")
    assert load_desktop_state(path)["zoom"] == 1.6

    path.write_text(json.dumps({"version": 1, "zoom": 0.2}), encoding="utf-8")
    assert load_desktop_state(path)["zoom"] == 0.8

    path.write_text(json.dumps({"version": 1, "zoom": True}), encoding="utf-8")
    assert "zoom" not in load_desktop_state(path)

    # Roundtrip via DesktopStateStore must preserve zoom
    path.write_text(json.dumps({"version": 1, "zoom": 1.25, "main": {"width": 1200, "height": 800}}), encoding="utf-8")
    store = DesktopStateStore(path, debounce_seconds=0)
    store.record_window_geometry("main", {"x": 50, "y": 60, "width": 1300, "height": 820})
    store.flush()
    reloaded = json.loads(path.read_text(encoding="utf-8"))
    assert reloaded["zoom"] == 1.25
    assert reloaded["main"]["width"] == 1300

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_handoff_types_api_and_desktop_folder_bridge_are_explicit():
    types = read("frontend/src/types.ts")
    api = read("frontend/src/api.ts")
    bridge = read("frontend/src/desktopBridge.ts")
    assert "export interface HandoffSettings" in types
    assert "export interface HandoffStatus" in types
    assert "recent_hotfolder" in types
    assert "handoffStatus:" in api
    assert "updateHandoffSettings:" in api
    assert "scanHandoffHotfolder:" in api
    assert "createHandoffPackage:" in api
    assert "createHandoffStems:" in api
    assert "prepareHandoffRenderedVocal:" in api
    assert "prepareHandoffClip:" in api
    assert "openDesktopFolderDialog" in api
    assert "openDesktopFolderDialog" in bridge
    assert "open_folder_dialog" in bridge


def test_handoff_panel_exposes_required_atoms_and_is_wired_into_export_inspector():
    panel_path = ROOT / "frontend/src/components/HandoffPanel.tsx"
    assert panel_path.exists()
    panel = panel_path.read_text(encoding="utf-8")
    for testid in [
        "handoff-panel",
        "handoff-enabled-toggle",
        "handoff-directory-input",
        "handoff-browse-button",
        "handoff-auto-render-toggle",
        "handoff-auto-export-toggle",
        "handoff-watch-toggle",
        "handoff-scan-button",
        "handoff-package-button",
        "handoff-stems-button",
        "handoff-vocal-track-select",
        "handoff-rendered-vocal-button",
        "handoff-clip-select",
        "handoff-clip-button",
        "handoff-status",
    ]:
        assert testid in panel
    assert "revealDesktopPath" in panel
    assert "handoffFileUrl" in panel
    render = read("frontend/src/components/RenderPanel.tsx")
    assert "HandoffPanel" in render
    assert "<HandoffPanel" in render
    assert "handoff-export-section" in render


def test_arrangement_context_menu_has_cross_type_handoff_atoms():
    arrangement = read("frontend/src/components/ArrangementView.tsx")
    assert arrangement.count("handoffClipToDaw") >= 1
    assert arrangement.count("Handoff clip to DAW") >= 3
    assert "prepareHandoffClip" in arrangement
    assert "'audio'" in arrangement and "'vocal'" in arrangement and "'midi'" in arrangement
    app = read("frontend/src/App.tsx")
    assert "handoff-global-hint" in app
    assert "addEventListener('handoff'" in app or "handoff: event =>" in app


def test_midi_clock_runtime_is_explicit_bounded_and_does_not_rewrite_tempo_map():
    runtime_path = ROOT / "frontend/src/midiClock.ts"
    assert runtime_path.exists()
    runtime = runtime_path.read_text(encoding="utf-8")
    assert "MIDI_CLOCK_PULSES_PER_QUARTER = 24" in runtime
    assert "MIDI_CLOCK_SPP_TICKS_PER_BEAT_DIVISOR = 4" in runtime
    assert "MIDI_CLOCK_RESYNC_THRESHOLD_SECONDS = 0.08" in runtime
    assert "MIDI_CLOCK_MIN_RESYNC_INTERVAL_SECONDS = 1.2" in runtime
    assert "createMidiClockState" in runtime
    assert "observeMidiClockPulse" in runtime
    assert "beginMidiClockTransport" in runtime
    assert "correctiveMidiClockSeek" in runtime
    assert "songPositionTicks" in runtime
    assert re.search(r"clamp\([^,]+,\s*0\.92,\s*1\.08\)", runtime)

    app = read("frontend/src/App.tsx")
    for token in ["0xf8", "0xfa", "0xfb", "0xfc", "0xf2", "handleMidiClockRealtime", "midiClockInputIdRef", "midiClockEnabledRef"]:
        assert token in app
    assert "correctiveMidiClockSeek" in app
    assert "clockReferenceTicks" in app
    handler = app[app.index("handleMidiClockRealtime"):]
    handler = handler[:handler.index("useEffect(() => {\n    if (!(navigator as any).requestMIDIAccess) return")]
    assert "setTempoMap" not in handler
    assert "tempo_map" not in handler


def test_transport_bar_exposes_midi_clock_controls_and_status():
    transport = read("frontend/src/components/TransportBar.tsx")
    app = read("frontend/src/App.tsx")
    for token in [
        "midiClockEnabled",
        "midiClockInputId",
        "midiClockStatus",
        "onMidiClockEnabledChange",
        "onMidiClockInputChange",
        "midi-clock-control",
        "midi-clock-enabled-toggle",
        "midi-clock-input-select",
        "midi-clock-status",
    ]:
        assert token in transport
    assert "midiInputDevices" in transport
    assert "midiClockEnabled={" in app
    assert "midiClockInputId={" in app
    assert "midiClockStatus={" in app
    assert "onMidiClockEnabledChange={" in app
    assert "onMidiClockInputChange={" in app
    assert "not time-stretched" in transport
    assert "No MIDI inputs are currently visible" in transport
    assert "Web MIDI is not available" in transport

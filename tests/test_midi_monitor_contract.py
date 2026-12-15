from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_vocal_midi_monitor_contract_is_explicit_and_persistent():
    app = (ROOT / "frontend/src/App.tsx").read_text(encoding="utf-8")
    mixer = (ROOT / "frontend/src/components/MixerPanel.tsx").read_text(encoding="utf-8")
    models = (ROOT / "bdf_studio/core/models.py").read_text(encoding="utf-8")
    editing = (ROOT / "bdf_studio/core/editing.py").read_text(encoding="utf-8")

    assert 'midi_input_mode: Literal["monophonic", "polyphonic"] = "monophonic"' in models
    assert 'midi_monitor_enabled: bool = True' in models
    assert '"midi_input_mode", "midi_monitor_enabled"' in editing
    assert 'midi_input_mode must be monophonic or polyphonic' in editing
    assert "ariaLabel={t('{name} MIDI input mode', { name: track.name })}" in mixer
    assert "aria-label={t('{name} MIDI monitor', { name: track.name })}" in mixer
    assert "MIDI monitor switch" in mixer
    assert 'function monitorMidiNoteOn' in app
    assert 'function midiMonitorTargetTrack' in app
    assert 'selectClassName="mixer-midi-mode"' in mixer
    assert "track.midi_monitor_enabled === false" in app
    assert "track.midi_input_mode || 'monophonic'" in app
    assert 'midiMonitorAudible(project, track) ? track.volume * projectMasterVolume(project) : 0' in app
    assert 'routedTrack?.midi_input_device_id' in app
    assert 'routedTrack?.midi_input_channel' in app
    assert 'sourceInputId' in app
    assert 'stopMonitoredMidiNote(key, false)' in app
    assert "window.addEventListener('blur', onWindowBlur)" in app

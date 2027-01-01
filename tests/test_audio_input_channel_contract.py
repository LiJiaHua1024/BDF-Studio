from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_audio_input_channel_routing_contract():
    app = (ROOT / 'frontend/src/App.tsx').read_text(encoding="utf-8")
    transport = (ROOT / 'frontend/src/components/TransportBar.tsx').read_text(encoding="utf-8")
    constraints = (ROOT / 'frontend/src/recordingConstraints.ts').read_text(encoding="utf-8")
    mixer = (ROOT / 'frontend/src/components/MixerPanel.tsx').read_text(encoding="utf-8")
    styles = (ROOT / 'frontend/src/styles.css').read_text(encoding="utf-8")

    assert 'audio_input_channels' in app
    assert 'audioInputChannelForTrack' in app
    assert 'setTrackAudioInputChannel' in app
    assert 'requestedChannel - 1, 0' in app
    assert 'recordingInputChannel' in transport
    assert 'extractAudioBufferChannel' in transport
    assert "import { buildRecordingAudioConstraints } from '../recordingConstraints'" in transport
    assert 'audioConstraints = buildRecordingAudioConstraints(requestedChannel' in transport
    assert 'channelCount = { ideal: Math.max(2, channel) }' in constraints
    assert 'echoCancellation: false' in constraints
    assert 'noiseSuppression: false' in constraints
    assert 'autoGainControl: false' in constraints
    assert "Input channel {channel} is unavailable" in transport
    assert 'mixer-audio-channel' in mixer
    assert 'audio input channel' in mixer
    assert '.mixer-input-row.audio-input' in styles

/** Shared microphone constraints for recording and latency estimation (RECD-01).
 *
 * Browser call processing (AEC / NS / AGC) attenuates loopback and steady tonal
 * signals, so both the Auto channel (0) and explicit input channels disable it.
 */
export function buildRecordingAudioConstraints(requestedChannel: number, deviceId?: string): MediaTrackConstraints {
  const channel = Math.max(0, Math.min(64, Math.round(requestedChannel || 0)))
  const constraints: MediaTrackConstraints = {
    echoCancellation: false,
    noiseSuppression: false,
    autoGainControl: false,
  }
  if (channel > 0) constraints.channelCount = { ideal: Math.max(2, channel) }
  if (deviceId) constraints.deviceId = { exact: deviceId }
  return constraints
}

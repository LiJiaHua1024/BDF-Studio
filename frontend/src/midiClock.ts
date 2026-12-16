export const MIDI_CLOCK_PULSES_PER_QUARTER = 24
export const MIDI_CLOCK_SPP_TICKS_PER_BEAT_DIVISOR = 4
export const MIDI_CLOCK_RESYNC_THRESHOLD_SECONDS = 0.08
export const MIDI_CLOCK_MIN_RESYNC_INTERVAL_SECONDS = 1.2

const MIN_PULSE_INTERVAL_MS = 7
const MAX_PULSE_INTERVAL_MS = 70
const BPM_SMOOTHING_ALPHA = 0.25

export interface MidiClockState {
  running: boolean
  clockActive: boolean
  clockDriven: boolean
  anchorTicks: number | null
  songPositionPending: boolean
  pulses: number
  lastPulseAtMs: number | null
  pulseIntervalsMs: number[]
  estimatedBpm: number | null
  corrections: number
  lastCorrectionAtMs: number | null
  lastDriftSeconds: number
}

export interface MidiClockStatusSnapshot {
  running: boolean
  clockActive: boolean
  clockDriven: boolean
  pulses: number
  estimatedBpm: number | null
  corrections: number
  lastDriftSeconds: number
}

export function clamp(value: number, minimum: number, maximum: number): number {
  return Math.min(maximum, Math.max(minimum, value))
}

export function createMidiClockState(): MidiClockState {
  return {
    running: false,
    clockActive: false,
    clockDriven: false,
    anchorTicks: null,
    songPositionPending: false,
    pulses: 0,
    lastPulseAtMs: null,
    pulseIntervalsMs: [],
    estimatedBpm: null,
    corrections: 0,
    lastCorrectionAtMs: null,
    lastDriftSeconds: 0,
  }
}

export function midiClockStatusSnapshot(state: MidiClockState): MidiClockStatusSnapshot {
  return {
    running: state.running,
    clockActive: state.clockActive,
    clockDriven: state.clockDriven,
    pulses: state.pulses,
    estimatedBpm: state.estimatedBpm,
    corrections: state.corrections,
    lastDriftSeconds: state.lastDriftSeconds,
  }
}

export function ticksPerMidiClockPulse(ppq: number): number {
  return Math.max(1, ppq) / MIDI_CLOCK_PULSES_PER_QUARTER
}

export function clockReferenceTicks(state: MidiClockState, ppq: number): number {
  return Math.max(0, Math.round((state.anchorTicks || 0) + state.pulses * ticksPerMidiClockPulse(ppq)))
}

export function songPositionTicks(midiBeats: number, ppq: number): number {
  // MIDI Song Position Pointer counts sixteenth-note "MIDI beats"; there are
  // four of them per quarter note regardless of the project PPQ resolution.
  return Math.max(0, Math.round((Math.max(0, midiBeats) * Math.max(1, ppq)) / MIDI_CLOCK_SPP_TICKS_PER_BEAT_DIVISOR))
}

function pulseCandidateBpm(intervalMs: number): number | null {
  if (!Number.isFinite(intervalMs) || intervalMs < MIN_PULSE_INTERVAL_MS || intervalMs > MAX_PULSE_INTERVAL_MS) return null
  return 60000 / (intervalMs * MIDI_CLOCK_PULSES_PER_QUARTER)
}

export function observeMidiClockPulse(state: MidiClockState, nowMs: number): MidiClockState {
  if (state.lastPulseAtMs !== null) {
    const intervalMs = nowMs - state.lastPulseAtMs
    if (Number.isFinite(intervalMs) && intervalMs >= MIN_PULSE_INTERVAL_MS && intervalMs <= MAX_PULSE_INTERVAL_MS) {
      state.pulseIntervalsMs.push(intervalMs)
      if (state.pulseIntervalsMs.length > MIDI_CLOCK_PULSES_PER_QUARTER) state.pulseIntervalsMs.shift()
      const ordered = state.pulseIntervalsMs.slice().sort((a, b) => a - b)
      const medianInterval = ordered[Math.floor((ordered.length - 1) / 2)]
      const candidate = pulseCandidateBpm(medianInterval)
      if (candidate !== null) {
        if (state.estimatedBpm === null) state.estimatedBpm = candidate
        else {
          // One jittery or dropped realtime message may not instantaneously rewrite
          // the estimate. Limit each pulse to ±8%, then apply a small bounded blend.
          const boundedCandidate = state.estimatedBpm * clamp(candidate / state.estimatedBpm, 0.92, 1.08)
          state.estimatedBpm = state.estimatedBpm + (boundedCandidate - state.estimatedBpm) * BPM_SMOOTHING_ALPHA
        }
      }
    }
  }
  state.lastPulseAtMs = nowMs
  if (state.running) state.pulses += 1
  state.clockActive = true
  return state
}

export function beginMidiClockTransport(state: MidiClockState, anchorTicks: number, _nowMs: number, continuing: boolean): MidiClockState {
  state.running = true
  state.clockDriven = true
  state.clockActive = true
  state.anchorTicks = Math.max(0, Math.round(anchorTicks))
  if (!continuing) state.pulses = 0
  // Start/Continue are transport commands, not clock pulses. Keeping the last
  // real pulse stamp preserves pre-start tempo evidence; when no pulse has been
  // seen yet the first interval only becomes measurable at the second pulse.
  state.lastDriftSeconds = 0
  return state
}

export function stopMidiClockTransport(state: MidiClockState): MidiClockState {
  state.running = false
  state.clockDriven = false
  state.lastPulseAtMs = null
  state.lastDriftSeconds = 0
  return state
}

export function resetMidiClockTransport(state: MidiClockState): MidiClockState {
  state.running = false
  state.clockActive = false
  state.clockDriven = false
  state.anchorTicks = null
  state.songPositionPending = false
  state.pulses = 0
  state.lastPulseAtMs = null
  state.pulseIntervalsMs = []
  state.estimatedBpm = null
  state.corrections = 0
  state.lastCorrectionAtMs = null
  state.lastDriftSeconds = 0
  return state
}

export function correctiveMidiClockSeek(driftSeconds: number, nowMs: number, lastCorrectionAtMs: number | null): boolean {
  if (!Number.isFinite(driftSeconds) || Math.abs(driftSeconds) <= MIDI_CLOCK_RESYNC_THRESHOLD_SECONDS) return false
  if (lastCorrectionAtMs !== null && (nowMs - lastCorrectionAtMs) / 1000 < MIDI_CLOCK_MIN_RESYNC_INTERVAL_SECONDS) return false
  return true
}

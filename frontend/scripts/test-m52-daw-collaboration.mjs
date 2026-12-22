import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-midi-clock-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/midiClock.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  MIDI_CLOCK_MIN_RESYNC_INTERVAL_SECONDS,
  MIDI_CLOCK_RESYNC_THRESHOLD_SECONDS,
  beginMidiClockTransport,
  clockReferenceTicks,
  correctiveMidiClockSeek,
  createMidiClockState,
  observeMidiClockPulse,
  songPositionTicks,
  stopMidiClockTransport,
} = require(join(outDir, 'midiClock.js'))

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const panel = read('../src/components/HandoffPanel.tsx')
const packageJson = read('../package.json')

test('MIDI Clock pure timing maps SPP and pulses onto project ticks truthfully', () => {
  assert.equal(songPositionTicks(16, 480), 1920)
  assert.equal(songPositionTicks(1, 480), 120)
  const state = createMidiClockState()
  beginMidiClockTransport(state, 240, 1000, false)
  for (let index = 0; index < 24; index++) observeMidiClockPulse(state, 1000 + (index + 1) * (60000 / (24 * 120)))
  assert.equal(state.pulses, 24)
  assert.equal(clockReferenceTicks(state, 480), 240 + 480)
})

test('MIDI Clock tempo estimation filters implausible intervals and remains bounded', () => {
  const state = createMidiClockState()
  beginMidiClockTransport(state, 0, 0, false)
  let now = 0
  for (let index = 0; index < 30; index++) {
    now += 60000 / (24 * 90)
    observeMidiClockPulse(state, now)
  }
  assert.ok(Math.abs(state.estimatedBpm - 90) < 1.5, `expected converged 90 BPM estimate, got ${state.estimatedBpm}`)
  const converged = state.estimatedBpm
  observeMidiClockPulse(state, now + 500)
  assert.ok(Math.abs(state.estimatedBpm - converged) < 2, 'one dropped/implausibly late pulse must not rewrite the estimate')
  const beforeJump = state.estimatedBpm
  observeMidiClockPulse(state, now + 500 + 8)
  assert.ok(state.estimatedBpm < beforeJump * 1.08 + 0.001, 'one implausibly fast/jittery pulse must remain bounded')
})

test('corrective seeks require both drift threshold and rate-limit eligibility', () => {
  assert.equal(MIDI_CLOCK_RESYNC_THRESHOLD_SECONDS, 0.08)
  assert.equal(MIDI_CLOCK_MIN_RESYNC_INTERVAL_SECONDS, 1.2)
  assert.equal(correctiveMidiClockSeek(0.079, 5000, null), false)
  assert.equal(correctiveMidiClockSeek(0.08, 5000, null), false)
  assert.equal(correctiveMidiClockSeek(0.081, 5000, null), true)
  assert.equal(correctiveMidiClockSeek(-0.081, 5000, null), true)
  assert.equal(correctiveMidiClockSeek(0.2, 6100, 5000), false)
  assert.equal(correctiveMidiClockSeek(0.2, 6201, 5000), true)
})

test('pure stop state no longer claims clock-driven transport', () => {
  const state = createMidiClockState()
  beginMidiClockTransport(state, 960, 100, false)
  observeMidiClockPulse(state, 120)
  stopMidiClockTransport(state)
  assert.equal(state.running, false)
  assert.equal(state.clockDriven, false)
})

test('handoff panel exposes copy/path/drag fallback and explicit hotfolder import atoms', () => {
  for (const pattern of [
    'handoff-copy-path-button',
    'copyTextToClipboard',
    'handoff-drag-out',
    'DownloadURL',
    'dataTransfer.setData',
    'handoff-import-incoming-button',
    'importAudioClip',
    'playheadTicks',
  ]) assert.ok(panel.includes(pattern), `HandoffPanel missing ${pattern}`)
  assert.ok(packageJson.includes('test-m52-daw-collaboration.mjs'), 'package.json must run the M5.2 structural/pure test')
})

test('Web MIDI permission access is opt-in until user connects or already granted', () => {
  const appSource = read('../src/App.tsx')
  const transportSource = read('../src/components/TransportBar.tsx')
  const mixerSource = read('../src/components/MixerPanel.tsx')

  assert.ok(appSource.includes('midiConnectRequested'), 'App tracks explicit MIDI connect intent')
  assert.ok(appSource.includes("permissions.query({ name: 'midi' })") || appSource.includes("permissions?.query"), 'App only probes permissions before explicit connect')
  assert.ok(transportSource.includes('midi-connect-button'), 'Transport popover exposes explicit MIDI connect button')
  assert.ok(mixerSource.includes('mixer-midi-connect-button'), 'Mixer strip exposes explicit MIDI connect button')
})

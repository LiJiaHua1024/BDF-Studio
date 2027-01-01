import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-block4a-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/recordingConstraints.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const { buildRecordingAudioConstraints } = require(join(outDir, 'recordingConstraints.js'))
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

test('RECD-01 Auto input channel disables echoCancellation/noiseSuppression/autoGainControl', () => {
  const auto = buildRecordingAudioConstraints(0)
  assert.equal(auto.echoCancellation, false)
  assert.equal(auto.noiseSuppression, false)
  assert.equal(auto.autoGainControl, false)
  assert.equal(auto.channelCount, undefined)
  assert.equal(auto.deviceId, undefined)

  const autoWithDevice = buildRecordingAudioConstraints(0, 'cable-output-id')
  assert.deepEqual(autoWithDevice, {
    echoCancellation: false,
    noiseSuppression: false,
    autoGainControl: false,
    deviceId: { exact: 'cable-output-id' },
  })

  const explicit = buildRecordingAudioConstraints(2, 'cable-output-id')
  assert.equal(explicit.echoCancellation, false)
  assert.equal(explicit.noiseSuppression, false)
  assert.equal(explicit.autoGainControl, false)
  assert.deepEqual(explicit.channelCount, { ideal: 2 })
  assert.deepEqual(explicit.deviceId, { exact: 'cable-output-id' })
  assert.deepEqual(buildRecordingAudioConstraints(4).channelCount, { ideal: 4 })
  assert.deepEqual(buildRecordingAudioConstraints(64.4).channelCount, { ideal: 64 })

  const transport = read('../src/components/TransportBar.tsx')
  const uses = transport.match(/buildRecordingAudioConstraints\(requestedChannel, props\.recordingInputDeviceId\)/g) || []
  assert.equal(uses.length, 2, 'both estimateRecordingLatency and startRecording must use the shared constraints')
  assert.doesNotMatch(transport, /echoCancellation:\s*true|noiseSuppression:\s*true|autoGainControl:\s*true/)
})

test('RECD-01 every getUserMedia audio capture path disables browser call processing', () => {
  for (const file of [
    '../src/App.tsx',
    '../src/components/LatencyCalibrationWizard.tsx',
    '../src/components/TransportBar.tsx',
    '../src/recordingConstraints.ts',
  ]) {
    const src = read(file)
    assert.doesNotMatch(src, /echoCancellation:\s*true/, file)
    assert.doesNotMatch(src, /noiseSuppression:\s*true/, file)
    assert.doesNotMatch(src, /autoGainControl:\s*true/, file)
  }
  const app = read('../src/App.tsx')
  assert.match(app, /echoCancellation: false, noiseSuppression: false, autoGainControl: false/)
})

test('HandoffPanel defaults expanded when handoff is enabled but respects manual toggle', () => {
  const handoff = read('../src/components/HandoffPanel.tsx')
  assert.match(handoff, /const \[expanded, setExpanded\] = useState<boolean \| null>\(null\)/)
  assert.match(handoff, /const panelOpen = expanded \?\? handoffEnabled\b/)
  assert.match(handoff, /onClick=\{\(\) => setExpanded\(!panelOpen\)\}/)
  const projectSwitch = handoff.match(/useEffect\(\(\) => \{\s*setExpanded\(null\)\s*actionSeqRef\.current \+= 1[\s\S]*?\}, \[props\.project\.id\]\)/)
  assert.ok(projectSwitch, 'project switch effect exists')
  assert.match(projectSwitch[0], /setExpanded\(null\)/)
})

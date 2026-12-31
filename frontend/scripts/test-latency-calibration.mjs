import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-latency-calibration-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/latencyCalibration.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  analyzeLatencyCapture,
  buildCalibrationTemplate,
  calibrationCaptureFrames,
  calibrationEmissions,
  createCalibrationChirp,
  LATENCY_CALIBRATION_FIRST_CHIRP_SECONDS,
} = require(join(outDir, 'latencyCalibration.js'))
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

function noise(index, amplitude, seed = 123456789) {
  let state = seed + index * 1013904223
  state ^= state << 13
  state ^= state >>> 17
  state ^= state << 5
  return amplitude * ((((state >>> 0) / 2 ** 32) * 2) - 1)
}

function syntheticCapture(sampleRate, delayMs, { signalGain = 0.45, noiseAmplitude = 0.005, echoes = [[1, 0]] } = {}) {
  const frames = calibrationCaptureFrames(sampleRate)
  const captureStartTime = 10
  const emissions = calibrationEmissions(captureStartTime + LATENCY_CALIBRATION_FIRST_CHIRP_SECONDS)
  const { template } = buildCalibrationTemplate(frames, sampleRate, captureStartTime, emissions)
  const capture = new Float32Array(frames)
  const directDelay = Math.round(sampleRate * delayMs / 1000)
  for (const [echoGain, echoMs] of echoes) {
    const delay = directDelay + Math.round(sampleRate * echoMs / 1000)
    for (let index = 0; index + delay < frames; index++) capture[index + delay] += template[index] * signalGain * echoGain
  }
  for (let index = 0; index < frames; index++) capture[index] += noise(index, noiseAmplitude)
  return { capture, captureStartTime, emissions }
}

test('calibration chirps are bounded short varied pulses and the template follows exact emission times', () => {
  const sampleRate = 48000
  const chirps = [0, 1, 2, 3, 4].map(variant => createCalibrationChirp(sampleRate, variant))
  assert.equal(chirps.length, 5)
  for (const chirp of chirps) {
    assert.ok(chirp.length >= 1000 && chirp.length <= 1200)
    assert.ok(Math.max(...chirp.map(Math.abs)) <= 0.33)
    assert.ok(chirp.some(value => Math.abs(value) > 0.1))
  }
  const signatures = new Set(chirps.map(chirp => Array.from(chirp.slice(100, 116), value => value.toFixed(5)).join(',')))
  assert.equal(signatures.size, chirps.length, 'calibration pulses must not form a periodic ambiguous repeated click')
  const captureStartTime = 20
  const firstTime = captureStartTime + 0.35
  const emissions = calibrationEmissions(firstTime)
  const gaps = emissions.slice(1).map((emission, index) => emission.time - emissions[index].time)
  assert.ok(new Set(gaps.map(gap => gap.toFixed(6))).size > 1, 'emission spacing must be irregular to avoid shifted-template correlation aliases')
  const frames = calibrationCaptureFrames(sampleRate)
  const { template, nonzeroIndexes, energy } = buildCalibrationTemplate(frames, sampleRate, captureStartTime, emissions)
  assert.ok(energy > 0)
  assert.equal(nonzeroIndexes[0], Math.round(0.35 * sampleRate))
  assert.ok(Math.max(...nonzeroIndexes) < Math.round(2.4 * sampleRate))
  assert.ok(template.some(value => value !== 0))
})

test('cross-correlation recovers an exact noisy 37 ms delay at 48 kHz', () => {
  const sampleRate = 48000
  const { capture, captureStartTime, emissions } = syntheticCapture(sampleRate, 37)
  const result = analyzeLatencyCapture(capture, sampleRate, captureStartTime, emissions)
  assert.equal(result.applicable, true)
  assert.equal(result.reason, 'ok')
  assert.equal(result.quality, 'high')
  assert.ok(Math.abs(result.latencyMs - 37) < 0.25, `expected 37ms, got ${result.latencyMs}`)
  assert.ok(result.confidence >= 90, `confidence too low: ${result.confidence}`)
  assert.ok(result.correlationSnrDb > 35, `correlation SNR too low: ${result.correlationSnrDb}`)
})

test('cross-correlation recovers delay at a non-48k host rate', () => {
  const sampleRate = 44100
  const { capture, captureStartTime, emissions } = syntheticCapture(sampleRate, 82.4, { noiseAmplitude: 0.003 })
  const result = analyzeLatencyCapture(capture, sampleRate, captureStartTime, emissions)
  assert.equal(result.applicable, true)
  assert.ok(Math.abs(result.latencyMs - 82.4) < 0.2, `expected 82.4ms, got ${result.latencyMs}`)
  assert.ok(result.confidence >= 80)
})

test('moderate broadband noise still preserves the direct-path measurement', () => {
  const sampleRate = 48000
  const { capture, captureStartTime, emissions } = syntheticCapture(sampleRate, 37, { signalGain: 0.12, noiseAmplitude: 0.03 })
  const result = analyzeLatencyCapture(capture, sampleRate, captureStartTime, emissions)
  assert.equal(result.applicable, true)
  assert.equal(result.quality, 'high')
  assert.ok(Math.abs(result.latencyMs - 37) < 0.25, `expected 37ms in noise, got ${result.latencyMs}`)
})

test('the earliest substantial correlation peak is preferred over stronger early reflections', () => {
  const sampleRate = 48000
  const { capture, captureStartTime, emissions } = syntheticCapture(sampleRate, 37, {
    signalGain: 0.35,
    noiseAmplitude: 0.004,
    echoes: [[0.8, 0], [1, 8], [0.75, 21]],
  })
  const result = analyzeLatencyCapture(capture, sampleRate, captureStartTime, emissions)
  assert.equal(result.applicable, true)
  assert.ok(Math.abs(result.latencyMs - 37) < 0.35, `reflection was selected instead of the direct path: ${result.latencyMs}`)
  assert.notEqual(result.quality, 'low')
})

test('a weaker but still resolvable direct path is preferred and honestly downgraded', () => {
  const sampleRate = 48000
  const { capture, captureStartTime, emissions } = syntheticCapture(sampleRate, 37, {
    signalGain: 0.35,
    noiseAmplitude: 0.004,
    echoes: [[0.15, 0], [1, 8]],
  })
  const result = analyzeLatencyCapture(capture, sampleRate, captureStartTime, emissions)
  assert.equal(result.applicable, true)
  assert.equal(result.quality, 'medium')
  assert.ok(Math.abs(result.latencyMs - 37) < 0.35, `reflection was selected instead of the weak direct path: ${result.latencyMs}`)
})

test('a direct path dominated by a much stronger reflection is rejected as ambiguous instead of reported as high confidence', () => {
  const sampleRate = 48000
  const { capture, captureStartTime, emissions } = syntheticCapture(sampleRate, 37, {
    signalGain: 0.35,
    noiseAmplitude: 0.004,
    echoes: [[0.1, 0], [1, 8]],
  })
  const result = analyzeLatencyCapture(capture, sampleRate, captureStartTime, emissions)
  assert.equal(result.applicable, false)
  assert.equal(result.reason, 'low-confidence')
  assert.equal(result.quality, 'low')
})

test('silence reports no-signal and cannot be applied', () => {
  const sampleRate = 48000
  const captureStartTime = 10
  const result = analyzeLatencyCapture(new Float32Array(calibrationCaptureFrames(sampleRate)), sampleRate, captureStartTime, calibrationEmissions(captureStartTime + 0.35))
  assert.equal(result.applicable, false)
  assert.equal(result.reason, 'no-signal')
  assert.equal(result.confidence, 0)
})

test('noise-only capture is low confidence and cannot be applied', () => {
  const sampleRate = 48000
  const frames = calibrationCaptureFrames(sampleRate)
  const capture = new Float32Array(frames)
  for (let index = 0; index < frames; index++) capture[index] = noise(index, 0.02)
  const captureStartTime = 10
  const result = analyzeLatencyCapture(capture, sampleRate, captureStartTime, calibrationEmissions(captureStartTime + 0.35))
  assert.equal(result.applicable, false)
  assert.equal(result.reason, 'low-confidence')
  assert.equal(result.quality, 'low')
  assert.ok(result.confidence < 40, `noise-only confidence should stay low: ${result.confidence}`)
})

test('a measured delay beyond the supported 500 ms compensation range is rejected rather than clamped', () => {
  const sampleRate = 48000
  const { capture, captureStartTime, emissions } = syntheticCapture(sampleRate, 520, { noiseAmplitude: 0.002 })
  const result = analyzeLatencyCapture(capture, sampleRate, captureStartTime, emissions)
  assert.equal(result.applicable, false)
  assert.equal(result.reason, 'out-of-range')
  assert.ok(result.latencyMs > 500, `expected >500ms measured detail, got ${result.latencyMs}`)
})

test('the supported compensation boundary accepts 500 ms but rejects 501 ms without clamping', () => {
  const sampleRate = 48000
  const acceptedInput = syntheticCapture(sampleRate, 500, { noiseAmplitude: 0.002 })
  const accepted = analyzeLatencyCapture(acceptedInput.capture, sampleRate, acceptedInput.captureStartTime, acceptedInput.emissions)
  assert.equal(accepted.applicable, true)
  assert.equal(accepted.reason, 'ok')
  assert.ok(Math.abs(accepted.latencyMs - 500) < 0.2, `expected 500ms, got ${accepted.latencyMs}`)
  const rejectedInput = syntheticCapture(sampleRate, 501, { noiseAmplitude: 0.002 })
  const rejected = analyzeLatencyCapture(rejectedInput.capture, sampleRate, rejectedInput.captureStartTime, rejectedInput.emissions)
  assert.equal(rejected.applicable, false)
  assert.equal(rejected.reason, 'out-of-range')
  assert.ok(rejected.latencyMs > 500, `expected >500ms measured detail, got ${rejected.latencyMs}`)
})

test('wizard transport worklet and bilingual safety wiring are structurally present', () => {
  const wizard = read('../src/components/LatencyCalibrationWizard.tsx')
  for (const pattern of [
    /Microphone permission was denied\. Allow microphone access in system settings, then retry the calibration\./,
    /The selected input device or channel is unavailable for raw calibration capture\./,
    /echoCancellation: false/,
    /noiseSuppression: false/,
    /autoGainControl: false/,
    /audioConstraints\.deviceId = \{ exact: props\.inputDeviceId \}/,
    /audioConstraints\.channelCount = \{ ideal: Math\.max\(2, requestedChannel\) \}/,
    /splitter\.connect\(merger, requestedChannel - 1, 0\)/,
    /zeroGain\.gain\.value = 0/,
    /captureNode\.connect\(zeroGain\)/,
    /analyzeLatencyCapture\(samples, ctx\.sampleRate, captureStartTime, emissions\)/,
    /disabled=\{!measurement\?\.applicable \|\| applied\}/,
    /props\.onApply\(milliseconds, measurement\)/,
    /runRef\.current \+= 1/,
    /track\.stop\(\)/,
    /ctx\.close\(\)/,
  ]) assert.match(wizard, pattern)
  assert.equal((wizard.match(/createMediaStreamSource/g) || []).length, 1)

  const transport = read('../src/components/TransportBar.tsx')
  assert.match(transport, /Measure acoustically…/)
  assert.match(transport, /LatencyCalibrationWizard/)
  assert.match(transport, /bdf_studio_record_latency_acoustic_measurement/)
  assert.match(transport, /applyLatencyCalibration/)
  assert.match(transport, /window\.localStorage\.setItem\('bdf_studio_record_latency_comp_ms', String\(appliedMs\)\)/)

  const worklet = read('../public/latency-capture-worklet.js')
  assert.match(worklet, /registerProcessor\('bdf-studio-latency-capture'/)
  assert.match(worklet, /currentFrame/)
  assert.match(worklet, /maximumFrames/)
  assert.doesNotMatch(worklet, /output\[[^]]+\]\[[^]]+\]\s*=\s*input/, 'capture worklet must not monitor microphone input audibly')

  const zh = read('../src/i18n/zhCN/shell.ts')
  for (const text of ['声学延迟校准', '开始测量', '应用补偿', '相关性信噪比', '高置信度']) {
    assert.ok(zh.includes(text), `missing zh-CN calibration text: ${text}`)
  }
})

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

function loadProcessor(hostSampleRate = 48000) {
  const code = read('../public/loudness-worklet.js')
  let ProcessorCtor = null
  class AudioWorkletProcessor {
    constructor() {
      this.port = {
        onmessage: null,
        messages: [],
        postMessage(message) { this.messages.push(message) },
      }
    }
  }
  function registerProcessor(_name, ctor) { ProcessorCtor = ctor }
  new Function('sampleRate', 'AudioWorkletProcessor', 'registerProcessor', code)(hostSampleRate, AudioWorkletProcessor, registerProcessor)
  assert.ok(ProcessorCtor, 'worklet registers its processor constructor')
  return new ProcessorCtor()
}

function processSeconds(processor, seconds, sampleAt, { hostSampleRate = 48000, channels = 2 } = {}) {
  const frames = Math.round(seconds * hostSampleRate)
  const chunks = Math.ceil(frames / 128)
  for (let chunk = 0; chunk < chunks; chunk++) {
    const input = Array.from({ length: channels }, () => new Float32Array(128))
    const output = Array.from({ length: channels }, () => new Float32Array(128))
    for (let frame = 0; frame < 128; frame++) {
      const index = chunk * 128 + frame
      const value = sampleAt(index)
      for (let channel = 0; channel < channels; channel++) input[channel][frame] = value
    }
    processor.process([input], [output])
    if (chunk === 0) {
      for (let channel = 0; channel < channels; channel++) {
        for (let frame = 0; frame < 128; frame++) {
          assert.equal(output[channel][frame], input[channel][frame], 'monitor output must pass audio through unchanged')
        }
      }
    }
  }
  return processor.port.messages.at(-1)
}

function sine(index, amplitude = 0.5, frequency = 997, hostSampleRate = 48000) {
  return amplitude * Math.sin(2 * Math.PI * frequency * index / hostSampleRate)
}

test('realtime loudness worklet converges momentary short-term integrated and interpolated true peak', () => {
  const processor = loadProcessor()
  const reading = processSeconds(processor, 4, index => sine(index))
  assert.equal(reading.exact48k, true)
  assert.ok(Number.isFinite(reading.momentary), 'momentary loudness is finite')
  assert.ok(Number.isFinite(reading.shortTerm), 'short-term loudness is finite')
  assert.ok(Number.isFinite(reading.integrated), 'integrated loudness is finite')
  assert.ok(Math.abs(reading.momentary - reading.shortTerm) < 0.25, `M/S diverged unexpectedly: ${reading.momentary}/${reading.shortTerm}`)
  assert.ok(Math.abs(reading.shortTerm - reading.integrated) < 0.25, `S/I diverged unexpectedly: ${reading.shortTerm}/${reading.integrated}`)
  assert.ok(Math.abs(reading.integrated - -6.02) < 0.1, `0.5 stereo sine integrated loudness should match the ffmpeg BS.1770 reference near -6.0 LUFS, got ${reading.integrated}`)
  assert.ok(reading.truePeakDb > -6.3 && reading.truePeakDb < -5.7, `0.5 stereo sine true peak should be near -6.02 dBTP, got ${reading.truePeakDb}`)
  assert.ok(processor.integratedBlockEnergies.length > 20, 'overlapping 400ms integrated blocks accumulate during playback')
})

test('silence remains gated and silent rather than producing fake zero loudness or true peak', () => {
  const processor = loadProcessor()
  const reading = processSeconds(processor, 2, () => 0)
  assert.equal(reading.momentary, -120)
  assert.equal(reading.shortTerm, -120)
  assert.equal(reading.integrated, -120)
  assert.equal(reading.truePeakDb, -120)
})

test('leading gated silence does not materially dilute integrated program loudness', () => {
  const processor = loadProcessor()
  const reading = processSeconds(processor, 5, index => index < 48000 ? 0 : sine(index - 48000))
  assert.ok(processor.integratedBlockEnergies.every(energy => energy >= processor.absoluteGateEnergy), 'absolute-gated silent blocks are discarded rather than accumulated')
  assert.ok(reading.integrated > -8, `one second of leading silence should be gated out rather than dragging I far down: ${reading.integrated}`)
  assert.ok(Math.abs(reading.integrated - reading.shortTerm) < 0.5, `integrated program loudness should stay close to steady material: I ${reading.integrated}, S ${reading.shortTerm}`)
})

test('the relative ten LU gate excludes much quieter interleaved material', () => {
  const processor = loadProcessor()
  const reading = processSeconds(processor, 6, index => {
    const second = index / 48000
    const quiet = second >= 2 && second < 4
    return sine(index, quiet ? 0.005 : 0.5)
  })
  assert.ok(reading.integrated > -7.0, `quiet middle section should fall below the relative gate instead of pulling I toward -8 LU: ${reading.integrated}`)
  assert.ok(reading.integrated < -5.5, `loud material should still determine integrated loudness: ${reading.integrated}`)
})

test('true peak interpolation exceeds the raw sampled peak for an intersample maximum', () => {
  const processor = loadProcessor()
  const reading = processSeconds(processor, 0.25, index => 0.5 * Math.sin((2 * Math.PI * 12000 * index / 48000) + (Math.PI / 4)))
  const sampledPeakDb = 20 * Math.log10(0.5 * Math.SQRT1_2)
  assert.ok(reading.truePeakDb > sampledPeakDb + 0.5, `interpolated TP ${reading.truePeakDb} should exceed raw sampled peak ${sampledPeakDb}`)
  assert.ok(reading.truePeakDb < -6.2, `TP remains explicitly approximate rather than claiming exact reconstruction: ${reading.truePeakDb}`)
})

test('reset clears filter history windows integrated blocks and true peak state', () => {
  const processor = loadProcessor()
  processSeconds(processor, 1, index => sine(index))
  assert.ok(processor.integratedBlockEnergies.length > 0)
  assert.ok(processor.truePeakLinear > 0.4)
  processor.port.onmessage({ data: { type: 'reset', epoch: 7 } })
  assert.equal(processor.integratedBlockEnergies.length, 0)
  assert.equal(processor.truePeakLinear, 0)
  assert.equal(processor.momentaryFilled, 0)
  assert.equal(processor.shortFilled, 0)
  assert.equal(processor.states.length, 0)
  const reading = processSeconds(processor, 0.5, () => 0)
  assert.equal(reading.epoch, 7)
  assert.equal(reading.momentary, -120)
  assert.equal(reading.integrated, -120)
  assert.equal(reading.truePeakDb, -120)
})

test('non-48k host rate is explicitly approximate while still measuring', () => {
  const processor = loadProcessor(44100)
  const reading = processSeconds(processor, 1, index => sine(index, 0.5, 997, 44100), { hostSampleRate: 44100 })
  assert.equal(reading.exact48k, false)
  assert.equal(reading.sampleRate, 44100)
  assert.ok(Number.isFinite(reading.integrated))
})

test('transport mixer popup synchronization and bilingual loudness UI are structurally wired', () => {
  const app = read('../src/App.tsx')
  assert.match(app, /loudness: \{\s*\.\.\.playback\.current\.loudness,\s*history: playback\.current\.loudness\.history\.slice\(-120\),?\s*\}/, 'main window publishes a bounded live loudness snapshot with mixer levels')
  assert.match(app, /message\.type === 'loudness_reset'/)
  assert.match(app, /loudnessResetEpochs/)
  assert.match(app, /postMessage\(\{ type: 'reset', epoch \}\)/)
  assert.match(app, /type: 'loudness_reset_applied', projectId/)
  assert.match(app, /reading\.integrated = Number\(data\.integrated \?\? -120\)/)
  assert.match(app, /reading\.truePeakDb = Number\(data\.truePeakDb \?\? -120\)/)
  assert.match(app, /getLoudness=\{getLoudness\}/)
  assert.match(app, /onResetLoudness=\{resetLoudness\}/)
  assert.match(app, /loudnessSink\.gain\.value = 0/)

  const meter = read('../src/components/LoudnessMeter.tsx')
  for (const pattern of [
    /I \$\{format\(reading\.integrated\)\}/,
    /TP≈ \$\{format\(reading\.truePeakDb\)\}/,
    /export function CompactLoudnessMeter/,
    /transport-loudness-pill/,
    /window\.setInterval\(\(\) => draw\(\), 250\)/,
    /window\.setInterval\(\(\) => paint\(\), 250\)/,
  ]) assert.match(meter, pattern)

  const transport = read('../src/components/TransportBar.tsx')
  assert.match(transport, /CompactLoudnessMeter/)
  assert.match(transport, /getLoudness\?\(\): LoudnessReading/)

  const sync = read('../src/desktopBridge.ts')
  assert.match(sync, /loudness\?: LoudnessReading/)
  assert.match(sync, /type: 'loudness_reset'/)
  assert.match(sync, /type: 'loudness_reset_applied'/)

  const subWindow = read('../src/components/SubWindowApp.tsx')
  assert.match(subWindow, /getSyncedLoudness/)
  assert.match(subWindow, /requestLoudnessReset/)
  assert.match(subWindow, /type: 'loudness_reset', projectId/)
  assert.match(subWindow, /message\.type === 'loudness_reset_applied'/)
  assert.match(subWindow, /loudnessResetPendingRef/)
  assert.match(subWindow, /getLoudness=\{getSyncedLoudness\}/)
  assert.match(subWindow, /onResetLoudness=\{requestLoudnessReset\}/)

  const zh = read('../src/i18n/zhCN/shell.ts')
  for (const text of ['综合响度', '复位实时响度测量', '实时主控响度监视器']) {
    assert.ok(zh.includes(text), `missing zh-CN loudness text: ${text}`)
  }
})

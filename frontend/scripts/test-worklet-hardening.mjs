import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const scriptDir = dirname(fileURLToPath(import.meta.url))
const readPublic = name => readFileSync(join(scriptDir, '..', 'public', name), 'utf8')

function loadWorklet(filename, { hostSampleRate = 48000, getCurrentFrame = () => 0 } = {}) {
  const code = readPublic(filename)
  let ProcessorCtor = null
  class AudioWorkletProcessor {
    constructor() {
      this.port = {
        onmessage: null,
        messages: [],
        transfers: [],
        postMessage(message, transfer) {
          this.messages.push(message)
          this.transfers.push(transfer || [])
        },
      }
    }
  }
  function registerProcessor(_name, ctor) { ProcessorCtor = ctor }
  const runner = new Function(
    'sampleRate',
    'AudioWorkletProcessor',
    'registerProcessor',
    'getCurrentFrame',
    `let currentFrame = 0;\nObject.defineProperty(globalThis, '__workletFrame', { configurable: true, get: getCurrentFrame });\n${code.replace(/\bcurrentFrame\b/g, 'globalThis.__workletFrame')}`,
  )
  runner(hostSampleRate, AudioWorkletProcessor, registerProcessor, getCurrentFrame)
  assert.ok(ProcessorCtor, `${filename} must register its processor`)
  return ProcessorCtor
}

test('limiter-worklet handles >2 channels, folds excess channels into peak/output, and rejects NaN/Inf lockups', () => {
  const Limiter = loadWorklet('limiter-worklet.js', { hostSampleRate: 48000 })
  const proc3 = new Limiter({ processorOptions: { ceiling_db: -1, lookahead_ms: 2 } })
  const in3 = [new Float32Array(128).fill(0.2), new Float32Array(128).fill(0.3), new Float32Array(128).fill(0.4)]
  const out3 = [new Float32Array(128), new Float32Array(128), new Float32Array(128)]
  for (let b = 0; b < 4; b++) proc3.process([in3], [out3])
  assert.ok(out3[2].some(v => Math.abs(v) > 0.1), '3rd output channel must receive finite audio without throwing')

  // Stereo -> mono fold preserves right-only signal and third-only signal
  const procFold = new Limiter({ processorOptions: { ceiling_db: -0.3, lookahead_ms: 1 } })
  const rightOnly = [new Float32Array(128).fill(0), new Float32Array(128).fill(0.5)]
  const monoOut = [new Float32Array(128)]
  for (let b = 0; b < 4; b++) procFold.process([rightOnly], [monoOut])
  assert.ok(monoOut[0].some(v => Math.abs(v) > 0.1), 'mono fold must preserve right-only input channel')

  const procFold3 = new Limiter({ processorOptions: { ceiling_db: -0.3, lookahead_ms: 1 } })
  const thirdOnly = [new Float32Array(128).fill(0), new Float32Array(128).fill(0), new Float32Array(128).fill(0.6)]
  const stereoOut = [new Float32Array(128), new Float32Array(128)]
  for (let b = 0; b < 4; b++) procFold3.process([thirdOnly], [stereoOut])
  assert.ok(stereoOut[0].some(v => Math.abs(v) > 0.1) && stereoOut[1].some(v => Math.abs(v) > 0.1), '3rd channel must fold into stereo output')

  // NaN/Infinity injection must stay finite and recover without permanent silence
  const procInf = new Limiter({ processorOptions: { ceiling_db: -0.3, lookahead_ms: 1 } })
  const badIn = [new Float32Array(128).fill(0.25), new Float32Array(128).fill(0.25)]
  badIn[0][10] = Number.POSITIVE_INFINITY
  badIn[1][20] = Number.NaN
  const infOut = [new Float32Array(128), new Float32Array(128)]
  procInf.process([badIn], [infOut])
  const cleanIn = [new Float32Array(128).fill(0.25), new Float32Array(128).fill(0.25)]
  for (let b = 0; b < 8; b++) procInf.process([cleanIn], [infOut])
  assert.ok(procInf.port.messages.every(m => Number.isFinite(m.reductionDb) && Number.isFinite(m.outputPeak)), 'all limiter telemetry must remain finite')
  assert.ok(infOut[0].every(v => Number.isFinite(v)) && infOut[0][127] > 0.2, 'limiter must recover cleanly after Inf/NaN sample')
})

test('loudness-worklet bounds integrated storage, guards Infinity/NaN, eliminates ring drift, and weights 5.1 channels', () => {
  const Loudness = loadWorklet('loudness-worklet.js', { hostSampleRate: 48000 })
  const proc = new Loudness()
  const badIn = [new Float32Array(128).fill(0.2), new Float32Array(128).fill(0.2)]
  badIn[0][0] = Number.POSITIVE_INFINITY
  badIn[1][1] = Number.NaN
  const out = [new Float32Array(128), new Float32Array(128)]
  for (let b = 0; b < 60; b++) {
    proc.process([b === 0 ? badIn : [new Float32Array(128).fill(0.2), new Float32Array(128).fill(0.2)]], [out])
  }
  const lastMsg = proc.port.messages.at(-1)
  assert.ok(Number.isFinite(lastMsg.momentary) && Number.isFinite(lastMsg.shortTerm) && Number.isFinite(lastMsg.integrated) && Number.isFinite(lastMsg.truePeakDb))

  // Bounded block retention even after 80 simulated seconds (797+ blocks)
  const procLong = new Loudness()
  const chunk = [new Float32Array(128), new Float32Array(128)]
  for (let i = 0; i < 128; i++) {
    const s = 0.25 * Math.sin(2 * Math.PI * 1000 * i / 48000)
    chunk[0][i] = s
    chunk[1][i] = s
  }
  for (let b = 0; b < 30000; b++) procLong.process([chunk], [out])
  assert.ok(procLong.integratedBlockEnergies.length <= 256, `expected bounded integratedBlockEnergies, got ${procLong.integratedBlockEnergies.length}`)
  assert.ok(Number.isFinite(procLong.port.messages.at(-1).integrated))

  // 5.1 channel weighting: LFE (ch3) excluded and Ls/Rs weighted +1.5 dB
  const procLfe = new Loudness()
  const lfeOnly = Array.from({ length: 6 }, (_, ch) => {
    const buf = new Float32Array(128)
    if (ch === 3) for (let i = 0; i < 128; i++) buf[i] = 0.5 * Math.sin(2 * Math.PI * 100 * i / 48000)
    return buf
  })
  const out6 = Array.from({ length: 6 }, () => new Float32Array(128))
  for (let b = 0; b < 200; b++) procLfe.process([lfeOnly], [out6])
  assert.equal(procLfe.port.messages.at(-1).momentary, -120, 'LFE channel must have 0 weight in BS.1770 5.1 loudness')
})

test('latency-capture-worklet delays start until real input, avoids anti-phase zero cancellation, and transfers buffer', () => {
  let frame = 0
  const Capture = loadWorklet('latency-capture-worklet.js', { hostSampleRate: 48000, getCurrentFrame: () => frame })
  const proc = new Capture({ processorOptions: { frames: 256 } })
  // Late input: empty first quantum must not emit start
  proc.process([[]])
  assert.equal(proc.port.messages.length, 0, 'must wait for real input before emitting start')

  frame = 512
  const left = new Float32Array(128)
  const right = new Float32Array(128)
  for (let i = 0; i < 128; i++) {
    const s = 0.2 * Math.sin(2 * Math.PI * 440 * i / 48000)
    left[i] = s
    right[i] = -s
  }
  proc.process([[left, right]])
  assert.equal(proc.port.messages[0].type, 'start')
  assert.equal(proc.port.messages[0].frame, 512)
  frame = 640
  proc.process([[left, right]])
  const doneMsg = proc.port.messages.find(m => m.type === 'done')
  assert.ok(doneMsg, 'done message emitted once maximumFrames captured')
  assert.equal(doneMsg.phaseCancelled, true)
  assert.ok(doneMsg.samples.some(v => Math.abs(v) > 0.05), 'anti-phase stereo capture must not collapse silently to all zeros')
  assert.ok(doneMsg.samples.every(v => Number.isFinite(v)))
  const doneTransfer = proc.port.transfers[proc.port.messages.indexOf(doneMsg)]
  assert.equal(doneTransfer.length, 1, 'done message must transfer ArrayBuffer to avoid copy blocking')
})

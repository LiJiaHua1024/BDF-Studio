import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W35-D1: App rebuildMonitorEffects guards retry loop & cleanup, schedulePlayback chordBuffer guards past-end seeks', () => {
  const app = read('App.tsx')
  assert.match(app, /failedEffectSignature\?: string/)
  assert.match(app, /if \(signature !== graph\.effectSignature && signature !== graph\.failedEffectSignature\)/)
  assert.match(app, /graph\.failedEffectSignature = nextSignature/)
  assert.match(app, /if \(chordScheduled\) \{\s*\n\s*nextSources\.push\(source\)/)
  assert.doesNotMatch(app, /Math\.min\(Math\.max\(0, chordBuffer\.duration - 0\.03\), localOffset\)/)
})

test('W35-D2: PianoRoll pitchEraseRef button scoping, GeneralMidiEditor marquee guards, Automation/Tempo/Chord/Signature button-0 & active-drag guards', () => {
  const pr = read('components/PianoRoll.tsx')
  assert.match(pr, /const pitchEraseRef = useRef<\{ minTick: number; maxTick: number; button: 0 \| 2 \} \| null>\(null\)/)
  assert.match(pr, /if \(pitchEraseRef\.current\?\.button === 2\)/)
  assert.match(pr, /if \(pitchEraseRef\.current\?\.button === 0\)/)
  assert.match(pr, /if \(event\.button !== 0\) \{\s*\n\s*if \(!hasActivePianoDrag\(\) && event\.buttons === 0\) \{\s*\n\s*try \{\s*\n\s*if \(canvasRef\.current\?\.hasPointerCapture\?\.\(event\.pointerId\)\)/)

  const gm = read('components/GeneralMidiEditor.tsx')
  assert.equal((gm.match(/if \(dragRef\.current \|\| controlDragRef\.current \|\| controlMarqueeRef\.current \|\| noteMarqueeRef\.current\) return/g) || []).length, 3)

  const auto = read('components/AutomationLane.tsx')
  assert.match(auto, /const startBreathPointerTx = useCallback\(\(event: React\.PointerEvent\) => \{\s*\n\s*if \(event\.button !== 0\) return/)
  assert.match(auto, /function onPointerUp\(event: React\.PointerEvent\) \{\s*\n\s*if \(event\.button !== 0\) \{/)

  for (const rel of ['components/TempoLane.tsx', 'components/ChordLane.tsx', 'components/SignatureLane.tsx']) {
    const src = read(rel)
    assert.match(src, /if \(dragRef\.current\) return/)
    assert.match(src, /function onPointerUp\(event: React\.PointerEvent\) \{\s*\n\s*if \(event\.button !== 0\) \{/)
  }
})

test('W35-D3: VideoMonitor playAttemptSeqRef, ArrangementView opposite-fade clamp & project-switch window drag cleanup', () => {
  const vm = read('components/VideoMonitor.tsx')
  assert.match(vm, /const playAttemptSeqRef = useRef\(0\)/)
  assert.match(vm, /if \(disposed \|\| playAttemptSeqRef\.current !== attemptSeq\) return/)

  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /for \(const cleanup of Array\.from\(activeWindowDragCleanupsRef\.current\)\) cleanup\(\)/)
  assert.match(arr, /clip\.fade_in_ticks = Math\.min\(fade, Math\.max\(0, dur - \(clip\.fade_out_ticks \|\| 0\)\)\)/)
  assert.match(arr, /clip\.fade_out_ticks = Math\.min\(fade, Math\.max\(0, dur - \(clip\.fade_in_ticks \|\| 0\)\)\)/)
  assert.match(arr, /paired\.fade_out_ticks = Math\.max\(0, Math\.min\(pairedMax, Math\.max\(0, paired\.duration_ticks - \(paired\.fade_in_ticks \|\| 0\)\), drag\.pairedOriginalFade - deltaTicks\)\)/)
})

test('W35-D4: HandoffPanel scanStatusSeq, SystemDiagnosticsPanel refreshSeqRef, RenderPanel soundRefUploadSeqRef', () => {
  const handoff = read('components/HandoffPanel.tsx')
  assert.match(handoff, /const scanStatusSeq = \+\+statusSeqRef\.current/)
  assert.match(handoff, /statusSeqRef\.current === scanStatusSeq/)

  const diag = read('components/SystemDiagnosticsPanel.tsx')
  assert.match(diag, /const refreshSeqRef = useRef\(0\)/)
  assert.match(diag, /if \(!mountedRef\.current \|\| refreshSeqRef\.current !== seq\) return/)

  const rp = read('components/RenderPanel.tsx')
  assert.match(rp, /const soundRefUploadSeqRef = useRef\(0\)/)
  assert.match(rp, /soundRefUploadSeqRef\.current !== uploadSeq/)
})

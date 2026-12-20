import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W36-D1: App rebuildMonitorEffects clears stale signature/error, catches schedulePlayback rejections, tears down on unmount, and translates monitor error', () => {
  const app = read('App.tsx')
  assert.match(app, /graph\.effectSignature = ''/)
  assert.match(app, /else if \(signature === graph\.effectSignature && graph\.failedEffectSignature\)/)
  assert.match(app, /prev\[trackId\]\?\.active && prev\[trackId\]\?\.error\s*\?\s*\{ \.\.\.prev, \[trackId\]: \{ active: true, error: '' \} \}/)
  assert.match(app, /try \{\s*\n\s*const ok = await rebuildPromise/)
  assert.match(app, /stopPlaybackAudioRef\.current\(\)\s*\n\s*cancelAnimationFrame\(playback\.current\.raf\)/)

  const zhShell = read('i18n/zhCN/shell.ts')
  assert.match(zhShell, /'Audio playback context could not be resumed for input monitoring\.':/)
})

test('W36-D2: Dedicated onPointerCancel handlers, button-scoped releasePointerCapture, AutomationLane button-0 onRelease, PianoRoll & GM marquee guards', () => {
  for (const rel of ['components/TempoLane.tsx', 'components/ChordLane.tsx', 'components/SignatureLane.tsx', 'components/VideoLane.tsx']) {
    const src = read(rel)
    assert.match(src, /function onPointerCancel\(event: React\.PointerEvent\)/)
    assert.match(src, /onPointerCancel=\{onPointerCancel\}/)
    assert.doesNotMatch(src, /onPointerCancel=\{onPointerUp\}/)
    assert.match(src, /if \(!dragRef\.current && event\.buttons === 0\) releasePointerCaptureSafe\(event\.pointerId\)/)
  }

  const auto = read('components/AutomationLane.tsx')
  assert.equal((auto.match(/if \(native\.type === 'pointerup' && \(native as PointerEvent\)\.button !== 0\) return/g) || []).length, 2)
  assert.match(auto, /onPointerUp=\{event => \{ if \(event\.button === 0\) finishGlobalPointerTx\(\) \}\}/)
  assert.match(auto, /onPointerUp=\{event => \{ if \(event\.button === 0\) finishBreathPointerTx\(\) \}\}/)
  assert.match(auto, /if \(!hasActiveDrag && event\.buttons === 0\) releasePointerCaptureSafe\(event\.pointerId\)/)

  const pr = read('components/PianoRoll.tsx')
  assert.match(pr, /function hasActivePianoDrag\(\)/)
  assert.equal((pr.match(/if \(hasActivePianoDrag\(\)\) return/g) || []).length, 2)
  assert.equal((pr.match(/if \(!hasActivePianoDrag\(\) && event\.buttons === 0\) \{/g) || []).length, 2)

  const gm = read('components/GeneralMidiEditor.tsx')
  assert.match(gm, /!dragRef\.current && !controlDragRef\.current && !controlMarqueeRef\.current && !noteMarqueeRef\.current && start && Math\.hypot/)
  assert.equal((gm.match(/if \(!dragRef\.current && !controlDragRef\.current && !controlMarqueeRef\.current && !noteMarqueeRef\.current && event\.buttons === 0\)/g) || []).length, 2)
})

test('W36-D3: ArrangementView button-scoped window/canvas drags & object-copied automationOriginals; TransportBar clears drafts on project switch', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /button: number = 0/)
  assert.match(arr, /if \(native\.button !== button\) return/)
  assert.match(arr, /registerWindowPointerDrag\(move, \(\) => \{\}, undefined, 1\)/)
  assert.match(arr, /if \(!loopDragRef\.current && !marquee && !repaintDragRef\.current && !dragRef\.current && event\.buttons === 0\)/)
  assert.match(arr, /automationOriginals\?: Record<string, \{ ticks: number; \[key: string\]: any \}\[\]>/)
  assert.match(arr, /\.map\(point => \(\{ \.\.\.point, ticks: Math\.max\(0, point\.ticks \+ allowedDelta\) \}\)\)/)

  const tb = read('components/TransportBar.tsx')
  assert.match(tb, /setBpmDraft\(null\)\s*\n\s*bpmEditBaselineRef\.current = null\s*\n\s*setSignatureEdit\(null\)\s*\n\s*setSignatureEditError\(''\)/)
})

test('W36-D4: DawDialogProvider settledRef, RenderPanel upload seqs & cover reset, SystemDiagnosticsPanel catalog seqs & retry disabled, FlashScorePanel/VideoMonitor/HandoffPanel guards', () => {
  const dlg = read('components/daw/DawDialogProvider.tsx')
  assert.match(dlg, /settledRef\.current\.has\(current\)/)
  assert.match(dlg, /setQueue\(prev => \(prev\[0\] === current \? prev\.slice\(1\) : prev\)\)/)

  const rp = read('components/RenderPanel.tsx')
  assert.match(rp, /const sourceUploadSeqRef = useRef\(0\)/)
  assert.match(rp, /const referenceUploadSeqRef = useRef\(0\)/)
  assert.match(rp, /sourceUploadSeqRef\.current !== uploadSeq/)
  assert.match(rp, /referenceUploadSeqRef\.current !== uploadSeq/)
  assert.match(rp, /setCoverPreviewUrl\(''\)\s*\n\s*setCoverPreviewError\(readableError\(previewError\)\)/)

  const diag = read('components/SystemDiagnosticsPanel.tsx')
  assert.match(diag, /const sfRefreshSeqRef = useRef\(0\)/)
  assert.match(diag, /const dsRefreshSeqRef = useRef\(0\)/)
  assert.match(diag, /className="sys-install-retry-btn"\s*\n\s*disabled=\{installRunning \|\| startingProfile !== null\}/)

  const flash = read('components/FlashScorePanel.tsx')
  assert.match(flash, /disabled=\{importing \|\| retaking \|\| submitting\}/)

  const vm = read('components/VideoMonitor.tsx')
  assert.match(vm, /className="video-composer-new" disabled=\{busy\}/)

  const handoff = read('components/HandoffPanel.tsx')
  assert.match(handoff, /activeProjectIdRef\.current === targetProjectId && statusSeqRef\.current === statusSeq/)
})

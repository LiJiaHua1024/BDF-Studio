import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const frontendDir = fileURLToPath(new URL('..', import.meta.url))
const outDir = mkdtempSync(join(tmpdir(), 'bdf-round3-fixes-'))

execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/addLayer.ts',
  'src/api.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: frontendDir, stdio: 'inherit' })

const { addLayerSelectionValid, validateAddLayerForm } = require(join(outDir, 'addLayer.js'))
const { whenAuthSessionReady } = require(join(outDir, 'api.js'))

test.after(() => {
  rmSync(outDir, { recursive: true, force: true })
})

test('addLayerSelectionValid & validateAddLayerForm allow >600s ranges when useFullProjectContext is false (H4-2)', () => {
  assert.equal(addLayerSelectionValid(610, 620, true), false)
  assert.equal(addLayerSelectionValid(610, 620, false), true)
  const rejected = validateAddLayerForm({
    layerType: 'backing_vocals',
    customInstrument: '',
    caption: 'Warm harmonies',
    lyrics: 'la',
    selectionStart: 610,
    selectionEnd: 620,
    useFullProjectContext: true,
  })
  assert.ok(rejected.length > 0, 'expected >600s range to be rejected when full-project context is enabled')
  const allowed = validateAddLayerForm({
    layerType: 'backing_vocals',
    customInstrument: '',
    caption: 'Warm harmonies',
    lyrics: 'la',
    selectionStart: 610,
    selectionEnd: 620,
    useFullProjectContext: false,
  })
  assert.equal(allowed, '')

  const panelSrc = readFileSync(join(frontendDir, 'src/components/AddLayerPanel.tsx'), 'utf-8')
  assert.ok(panelSrc.includes('addLayerSelectionValid(selectionStart, selectionEnd, useFullProjectContext)'))
  assert.ok(panelSrc.includes('useFullProjectContext })'))
})

test('whenAuthSessionReady returns a Promise and shared eventStream gates EventSource behind it (H3-3)', async () => {
  const ready = whenAuthSessionReady()
  assert.ok(ready instanceof Promise)
  await ready
  const streamSrc = readFileSync(join(frontendDir, 'src/eventStream.ts'), 'utf-8')
  assert.ok(streamSrc.includes('whenAuthSessionReady().then('), 'eventStream.ts must await whenAuthSessionReady before opening EventSource')
  assert.ok(streamSrc.includes("new EventSource('/api/events')"))
  for (const rel of ['src/App.tsx', 'src/components/SubWindowApp.tsx', 'src/components/RenderPanel.tsx', 'src/components/HandoffPanel.tsx', 'src/components/TrackList.tsx', 'src/components/TransportBar.tsx', 'src/components/MixerPanel.tsx']) {
    const src = readFileSync(join(frontendDir, rel), 'utf-8')
    assert.ok(!src.includes("new EventSource('/api/events')"), `${rel} must use shared eventStream instead of opening EventSource directly`)
    assert.ok(src.includes('eventStream'), `${rel} must import shared eventStream`)
  }
})

test('GeneralMidiEditor guards create deadzone, button checks, hitNote bounds, ruler priority, and polish fixes (H1-1..H1-3)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/GeneralMidiEditor.tsx'), 'utf-8')
  assert.ok(src.includes('if (y < RULER_HEIGHT || y >= noteAreaBottom) return null'))
  assert.ok(src.includes('if (!selectedControlIds.includes(hitPoint.id)) setSelectedControlIds([hitPoint.id])'))
  assert.ok(src.includes('canvasRef.current?.hasPointerCapture?.(event.pointerId)'))
  assert.ok(src.includes('Math.abs(pos.x - drag.startX) >= 4'))
  assert.ok(src.includes('snappedEnd <= drag.originalStart'))
  const pdStart = src.indexOf('function onPointerDown(')
  const pdEnd = src.indexOf('function onPointerMove(')
  const pd = src.slice(pdStart, pdEnd)
  assert.ok(pd.indexOf('if (pos.y < RULER_HEIGHT)') < pd.indexOf('const hit = hitNote('), 'ruler click check must precede hitNote')
  assert.ok(pd.includes('if (event.button !== 0) return'))
})

test('AutomationLane snapshots otherPoints during live drag instead of destructive in-place dedupe (H1-4)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')
  assert.ok(src.includes('basePoint: EnvelopePoint; otherPoints: EnvelopePoint[]'))
  assert.ok(src.includes('clonePoints(pointDrag.otherPoints).filter(point => point.ticks !== nextTicks)'))
})

test('PianoRoll unifies clip pitch_cents via vocalAutomation helpers and closes vibrato/anchor transactions (H1-5..H1-6)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  assert.ok(src.includes('vocalAutomationPointsForLane, vocalClipAutomationBounds, writeVocalAutomationLanePoints'))
  assert.ok(!src.includes('vocalAutomationTarget('))
  assert.ok(src.indexOf('anchorSessionRef = useRef') < src.indexOf('[props.project.id, props.track?.id, props.clipId]'))
  assert.ok(src.includes('closeVibratoEditor()'))
  assert.ok(src.includes('anchorProjectIdRef.current'))
  assert.ok(src.includes('endTransactionRef.current()'))
})

test('ArrangementView handles frozen drags, trim bounds, Mod+J hover scope, and save flush (H2-1..H2-3, H2-5)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  assert.ok(src.includes('!item.trackItem.frozen'))
  assert.ok(src.includes('const minDelta = -Math.min(originalOffset, originalStart)'))
  assert.ok(src.includes('if (!arrangementHoverRef.current || !matchesShortcut(event, \'arrangement.consolidate\')'))
  assert.ok(src.includes('originalMidiSourceType'))
  assert.ok(src.includes('flushBeforeServerOp'))
})

test('SignatureLane, ChordLane, and VideoLane interaction guards (H2-4, H2-6, H2-7)', () => {
  const sig = readFileSync(join(frontendDir, 'src/components/SignatureLane.tsx'), 'utf-8')
  assert.ok(sig.includes('laneHoverRef.current'))
  assert.ok(sig.includes('signatureScopeActiveRef.current'))
  assert.ok(sig.includes('event.defaultPrevented'))
  assert.ok(sig.includes('stopImmediatePropagation()'))

  const chord = readFileSync(join(frontendDir, 'src/components/ChordLane.tsx'), 'utf-8')
  assert.ok(chord.includes('nextNeighborStart'))
  assert.ok(chord.includes('maxLoops'))

  const video = readFileSync(join(frontendDir, 'src/components/VideoLane.tsx'), 'utf-8')
  assert.ok(video.includes('if (event.button !== 0) return'))
  assert.ok(video.includes('onContextMenu={event => event.preventDefault()}'))
})

test('App.tsx playback latency, deferred loop token, meter cleanup, and save flushes (H3-1..H3-5)', () => {
  const src = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.ok(src.includes('planRoutingLatency(latencyProject'))
  assert.ok(src.includes('pendingLoopTokenRef'))
  assert.ok(src.includes('cleanupUncommittedMaster()'))
  assert.ok(src.includes('onFlushSave={flushPendingSave}'))
  assert.ok(!src.includes('await api.saveProject(current)'))
})

test('Panels, Portals, VideoMonitor scroll, and Grid StudioDock fixes (H4-1..H4-8)', () => {
  const flash = readFileSync(join(frontendDir, 'src/components/FlashScorePanel.tsx'), 'utf-8')
  assert.ok(flash.includes('sessionEpochRef'))
  assert.ok(flash.includes('!openRef.current'))

  const rp = readFileSync(join(frontendDir, 'src/components/RenderPanel.tsx'), 'utf-8')
  assert.ok(rp.includes('speechHasBlankRow'))
  assert.ok(rp.includes('sampleAuditionAudio.current.pause()'))
  assert.ok(rp.includes('if (project.id !== targetProjectId) return'))

  const tb = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  assert.ok(tb.includes("from 'react-dom'"))
  assert.ok(tb.includes('createPortal('))

  const trCss = readFileSync(join(frontendDir, 'src/styles/transport.css'), 'utf-8')
  assert.ok(trCss.includes('z-index: 200;'))
  assert.ok(trCss.includes('z-index: 202;'))

  const stCss = readFileSync(join(frontendDir, 'src/styles.css'), 'utf-8')
  assert.ok(stCss.includes('max-height: calc(100vh - 92px);'))

  const v2Css = readFileSync(join(frontendDir, 'src/styles/v2-studio.css'), 'utf-8')
  assert.ok(v2Css.includes('grid-template-columns: minmax(max-content, 1fr) minmax(0, auto) minmax(max-content, 1fr);'))
  assert.ok(v2Css.includes('.bdf-studio-dock-center'))
})

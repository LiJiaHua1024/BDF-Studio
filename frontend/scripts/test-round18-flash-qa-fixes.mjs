import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('App.tsx prioritizes Escape dismissal, keeps MIDI envelope ramps monotonic, and tears down input monitors on context invalidation (W18-D1-01..03)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')

  // W18-D1-01: single prioritized Escape listener handles voicePlacement -> renderAlert -> studioDrawerTab
  const escapeBlockMatch = app.match(/useEffect\(\(\) => \{\s*if \(!voicePlacement && !renderAlert && !studioDrawerTab\) return[\s\S]{0,1200}\}, \[voicePlacement, renderAlert, studioDrawerTab\]\)/)
  assert.ok(escapeBlockMatch, 'App.tsx should unify voicePlacement/renderAlert/studioDrawerTab Escape dismissal')
  const escapeBlock = escapeBlockMatch[0]
  const voiceIdx = escapeBlock.indexOf('if (voicePlacement)')
  const alertIdx = escapeBlock.indexOf('if (renderAlert)')
  const drawerIdx = escapeBlock.indexOf('if (studioDrawerTab)')
  assert.ok(voiceIdx > 0 && alertIdx > voiceIdx && drawerIdx > alertIdx, 'Escape priority must be voicePlacement -> renderAlert -> studioDrawerTab')
  assert.doesNotMatch(app, /if \(!studioDrawerTab\) return\s*const onEscape/)

  // W18-D1-02: MIDI note envelope timestamps remain strictly ordered for very short notes (< 98ms)
  assert.match(app, /const releaseStart = Math\.max\(start \+ 0\.01, Math\.min\(stop - 0\.01, endClock - 0\.018\)\)/)
  assert.match(app, /const attackEnd = Math\.min\(start \+ 0\.008, start \+ \(releaseStart - start\) \* 0\.5\)/)
  assert.match(app, /const decayEnd = Math\.min\(start \+ Math\.min\(0\.42, Math\.max\(0\.08, \(stop - start\) \* 0\.45\)\), releaseStart\)/)
  assert.match(app, /if \(decayEnd > attackEnd \+ 0\.002\) \{\s*noteGain\.gain\.exponentialRampToValueAtTime\(Math\.max\(0\.0002, velocityGain \* 0\.38\), decayEnd\)\s*\}/)

  for (const durationSec of [0.005, 0.025, 0.04, 0.08, 1.0]) {
    const start = 1.0
    const endClock = start + durationSec
    const stop = Math.max(start + 0.025, endClock + 0.07)
    const releaseStart = Math.max(start + 0.01, Math.min(stop - 0.01, endClock - 0.018))
    const attackEnd = Math.min(start + 0.008, start + (releaseStart - start) * 0.5)
    const decayEnd = Math.min(start + Math.min(0.42, Math.max(0.08, (stop - start) * 0.45)), releaseStart)
    assert.ok(attackEnd > start, `attackEnd must be > start for duration ${durationSec}s`)
    assert.ok(releaseStart >= attackEnd, `releaseStart must be >= attackEnd for duration ${durationSec}s`)
    assert.ok(stop > releaseStart, `stop must be > releaseStart for duration ${durationSec}s`)
    if (decayEnd > attackEnd + 0.002) {
      assert.ok(decayEnd > attackEnd && decayEnd <= releaseStart, `decayEnd must be ordered for duration ${durationSec}s`)
    }
  }

  // W18-D1-03: inputMonitorGraphsRef stores ctx, async start aborts if context replaced/closed, invalidatePlaybackOutput tears down active monitors
  assert.match(app, /inputMonitorGraphsRef = useRef<Map<string, \{ ctx: AudioContext;/)
  assert.match(app, /ctx\.state === 'closed' \|\| ctx !== sharedPlaybackContext/)
  assert.match(app, /inputMonitorGraphsRef\.current\.set\(trackId, \{ ctx, stream,/)
  assert.match(app, /for \(const \[trackId, graph\] of Array\.from\(inputMonitorGraphsRef\.current\.entries\(\)\)\) \{\s*if \(ctx && \(graph\.ctx !== ctx \|\| graph\.ctx\.state === 'closed'\)\) \{\s*stopInputMonitor\(trackId\)\s*continue\s*\}/)
  assert.match(app, /const invalidatePlaybackOutput = useCallback\(\(\) => \{\s*for \(const trackId of Array\.from\(inputMonitorRequestsRef\.current\.keys\(\)\)\)[\s\S]{0,360}stopInputMonitor\(trackId\)[\s\S]{0,360}closeSharedPlaybackContext\(\)/)
})

test('Lanes and ArrangementView guard pointer capture release, clamp tempo menu, redraw Automation cancel, and use native passive:false wheel handlers (W18-D2-01..04)', () => {
  for (const relPath of [
    'src/components/TempoLane.tsx',
    'src/components/ChordLane.tsx',
    'src/components/SignatureLane.tsx',
    'src/components/VideoLane.tsx',
    'src/components/ArrangementView.tsx',
  ]) {
    const src = readFileSync(join(frontendDir, relPath), 'utf-8')
    const rawCalls = [...src.matchAll(/\.releasePointerCapture\(/g)]
    assert.equal(rawCalls.length, 1, `${relPath} must only call releasePointerCapture inside releasePointerCaptureSafe`)
    assert.match(src, /function releasePointerCaptureSafe\(pointerId: number\)[\s\S]{0,180}hasPointerCapture\?\.\(pointerId\)/)
  }

  // W18-D2-03: TempoLane context menu clamps fixed coordinates within viewport
  const tempo = readFileSync(join(frontendDir, 'src/components/TempoLane.tsx'), 'utf-8')
  assert.match(tempo, /left: Math\.max\(8, Math\.min\(menu\.x, Math\.max\(8, window\.innerWidth - 180\)\)\)/)
  assert.match(tempo, /top: Math\.max\(8, Math\.min\(menu\.y, Math\.max\(8, window\.innerHeight - 120\)\)\)/)

  // W18-D2-04: AutomationLane onPointerCancel clears lineEnd preview and redraws (via cancelActiveCanvasDrag)
  const automation = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')
  assert.match(automation, /const cancelActiveCanvasDrag = useCallback\([\s\S]{0,700}dragRef\.current\.lineStart = undefined\s*dragRef\.current\.lineEnd = undefined[\s\S]{0,200}drawRef\.current\(\)/)
  assert.match(automation, /function onPointerCancel\(event: React\.PointerEvent\) \{\s*cancelActiveCanvasDrag\(\)\s*releasePointerCaptureSafe\(event\.pointerId\)\s*\}/)

  // Sibling passive:false native wheel hardening in SignatureLane and VideoLane
  for (const relPath of ['src/components/SignatureLane.tsx', 'src/components/VideoLane.tsx']) {
    const src = readFileSync(join(frontendDir, relPath), 'utf-8')
    assert.match(src, /wheelHandlerRef\.current = \(event: WheelEvent\) => \{\s*event\.preventDefault\(\)/)
    assert.match(src, /canvas\.addEventListener\('wheel', listener, \{ passive: false \}\)/)
    assert.doesNotMatch(src, /<canvas[^>]*onWheel=/)
  }
})

test('ArrangementView guards frozen tracks across paste, vocal split/color, MIDI import, and external/internal drops (W18-D3-01..03)', () => {
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')

  // W18-D3-01: arrangement paste checks frozen across whole vocal, audio, MIDI, and vocal-range items + prefers unfrozen fallback targets + disables frozen menu item
  assert.match(arr, /if \(wholeVocalClipboard && menuTrack\.frozen\) return frozenTrackMessage\(menuTrack\)/)
  const frozenPasteChecks = [...arr.matchAll(/if \(targetTrack\.frozen\) return frozenTrackMessage\(targetTrack\)/g)]
  assert.equal(frozenPasteChecks.length, 3, 'audio, midi, and vocal range paste loops must all check targetTrack.frozen')
  assert.match(arr, /function arrangementPasteTargetTrack[\s\S]{0,700}&& !track\.frozen/)
  assert.match(arr, /const copiedPartPasteProblem = !menuTrack[\s\S]{0,140}menuTrack\.frozen\s*\?\s*frozenTrackMessage\(menuTrack\)/)

  // W18-D3-02: setVocalClipColor & splitVocalClipAtCursor check frozen
  assert.match(arr, /function setVocalClipColor[\s\S]{0,220}if \(item\.track\.frozen\) \{\s*setClipToolError\(frozenTrackMessage\(item\.track\)\)\s*setMenu\(null\)\s*return\s*\}/)
  assert.match(arr, /async function splitVocalClipAtCursor[\s\S]{0,240}if \(item\.track\.frozen\) \{\s*setClipToolError\(frozenTrackMessage\(item\.track\)\)\s*setMenu\(null\)\s*return\s*\}/)

  // W18-D3-03 + sibling drop hardening: openMidiClipImport, runMidiClipImport, context menu button, handleExternalFileDrop, onMediaDrop check frozen before dialogs/flush
  assert.match(arr, /async function runMidiClipImport[\s\S]{0,280}if \(targetTrack\?\.frozen\) \{\s*setClipToolError\(frozenTrackMessage\(targetTrack\)\)\s*return\s*\}/)
  assert.match(arr, /async function openMidiClipImport[\s\S]{0,260}if \(targetTrack\?\.frozen\) \{\s*setClipToolError\(frozenTrackMessage\(targetTrack\)\)\s*setMenu\(null\)\s*return\s*\}/)
  assert.match(arr, /disabled=\{clipProcessing === 'midi-import' \|\| Boolean\(menuTrack\?\.frozen\)\}/)
  assert.match(arr, /async function handleExternalFileDrop[\s\S]{0,1400}if \(!mixedFiles && files\.length === 1 && pos\.track\?\.frozen\) \{\s*setClipToolError\(frozenTrackMessage\(pos\.track\)\)\s*return true\s*\}/)
  assert.match(arr, /if \(sampleDrag\) \{[\s\S]{0,900}if \(targetTrack\?\.frozen\) \{\s*setClipToolError\(frozenTrackMessage\(targetTrack\)\)\s*return\s*\}/)
  assert.match(arr, /if \(soundTarget\?\.frozen\) \{\s*setClipToolError\(frozenTrackMessage\(soundTarget\)\)\s*return\s*\}/)
  assert.match(arr, /if \(targetTrack\?\.frozen\) \{\s*setClipToolError\(frozenTrackMessage\(targetTrack\)\)\s*return\s*\}/)
})

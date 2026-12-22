import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('AutomationLane and GeneralMidiEditor never call unchecked releasePointerCapture (H1-1, H1-2)', () => {
  for (const relPath of [
    'src/components/AutomationLane.tsx',
    'src/components/GeneralMidiEditor.tsx',
  ]) {
    const src = readFileSync(join(frontendDir, relPath), 'utf-8')
    const rawCalls = [...src.matchAll(/\.releasePointerCapture\(/g)]
    assert.equal(rawCalls.length, 1, `${relPath} should only call releasePointerCapture inside releasePointerCaptureSafe`)
    assert.match(src, /function releasePointerCaptureSafe\(pointerId: number\)[\s\S]{0,180}hasPointerCapture\?\.\(pointerId\)/)
  }
})

test('PianoRoll filters disabled vocal clips in resolveNoteOverlaps, dynamically floors topPitch, and snapshots Shift-marquee baseIds (H1-3..H1-5)', () => {
  const pr = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  assert.match(pr, /const disabledClipIds = new Set\(\(track\.vocal_clips \|\| \[\]\)\.filter\(item => item\.disabled\)\.map\(item => item\.id\)\)/)
  assert.match(pr, /track\.notes = \[\.\.\.disabledSiblingNotes, \.\.\.otherNotes, \.\.\.resolvedActive\]\.sort\(byTimeOrder\)/)
  assert.match(pr, /function minTopPitchFor\(rowHeight: number\)/)
  assert.doesNotMatch(pr, /MIN_PITCH \+ 12/)
  assert.match(pr, /vibratoMarqueeRef\.current = \{ startX: x, startY: y, additive: event\.shiftKey, baseIds: event\.shiftKey \? \[\.\.\.selectedVibratoNoteIds\] : \[\] \}/)
  assert.match(pr, /anchorMarqueeRef\.current = \{ startX: x, startY: y, additive: event\.shiftKey, baseIds: event\.shiftKey \? \[\.\.\.selectedPitchAnchors\] : \[\] \}/)
  assert.match(pr, /setSelectedVibratoNoteIds\(marqueeDrag\.additive \? Array\.from\(new Set\(\[\.\.\.marqueeDrag\.baseIds, \.\.\.hits\]\)\) : hits\)/)
  assert.match(pr, /setSelectedPitchAnchors\(marqueeDrag\.additive \? Array\.from\(new Set\(\[\.\.\.marqueeDrag\.baseIds, \.\.\.hits\]\)\) : hits\)/)
  assert.match(pr, /setSelectedNoteIds\(drag\.additive \? Array\.from\(new Set\(\[\.\.\.\(drag\.baseIds \|\| \[\]\), \.\.\.hits\]\)\) : hits\)/)
})

test('ArrangementView handles waveform failures/retries, resets selection on project switch, strips 4 AI curves, and clamps clip fades (H2-1..H2-4)', () => {
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  const zh = readFileSync(join(frontendDir, 'src/i18n/zhCN/editors.ts'), 'utf-8')

  assert.match(arr, /if \(!path \|\| waveforms\[cacheKey\] \|\| waveformFailures\[cacheKey\]\) continue/)
  assert.match(arr, /function retryWaveform\(cacheKey: string\)/)
  assert.match(arr, /t\('Waveform unavailable'\)/)
  assert.match(arr, /if \(!ruler\) return/)
  assert.doesNotMatch(arr, /if \(!ruler \|\| !waveform\) return/)

  assert.match(arr, /if \(prevProjectIdRef\.current === props\.project\.id\) return[\s\S]{0,400}setRangeSelection\(null\)/)
  assert.match(arr, /delete movedClip\.controller_curves\.vibrato\s*delete movedClip\.controller_curves\.brightness\s*delete movedClip\.controller_curves\.volume\s*delete movedClip\.controller_curves\.attack/)
  assert.match(arr, /function clampClipFades\(/)
  assert.ok((arr.match(/clampClipFades\(/g) || []).length >= 7)

  assert.match(app, /const clampedFadeInTicks = Math\.min\(Math\.max\(0, item\.fadeInTicks \|\| 0\), effectiveDurationTicks\)/)
  assert.match(app, /const clampedMidiFadeIn = Math\.min\(Math\.max\(0, clip\.fade_in_ticks \|\| 0\), clipDur\)/)
  assert.ok(zh.includes("'Waveform unavailable':"))
})

test('ChordLane allows un-looping back to 0 and VideoLane/VideoPictureControls clamp visual fades within durationMs (H2-5, H2-6)', () => {
  const chord = readFileSync(join(frontendDir, 'src/components/ChordLane.tsx'), 'utf-8')
  const vpc = readFileSync(join(frontendDir, 'src/components/VideoPictureControls.tsx'), 'utf-8')
  const vl = readFileSync(join(frontendDir, 'src/components/VideoLane.tsx'), 'utf-8')
  const zh = readFileSync(join(frontendDir, 'src/i18n/zhCN/editors.ts'), 'utf-8')

  assert.match(chord, /Math\.max\(0, drag\.originalLoops \+ Math\.round\(deltaTicks \/ Math\.max\(1, clip\.duration_ticks\)\)\)/)
  assert.match(chord, /\{t\('Remove loop'\)\}/)
  assert.ok(zh.includes("'Remove loop':"))

  assert.match(vpc, /const durationMs = Math\.max\(0, Math\.floor\(tickDurationSeconds\(props\.project, clip\.start_ticks, clip\.duration_ticks\) \* 1000\)\)[\s\S]{0,120}const bounded = Math\.max\(0, Math\.min\(600000, durationMs, Math\.round\(value\)\)\)/)
  assert.match(vl, /if \('fade_in_ms' in sanitized \|\| 'fade_out_ms' in sanitized\)/)
})

test('TransportBar, App, and SubWindowApp fix project-switch recording leak, stopped mixer loudness, deletion resurrection, loop wrap, auto-punch loop boundary, and SSE deletion stop (H3-1..H3-6)', () => {
  const bar = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  const sub = readFileSync(join(frontendDir, 'src/components/SubWindowApp.tsx'), 'utf-8')

  assert.match(bar, /function cancelActiveRecording\(\)/)
  assert.match(bar, /if \(prevProjectIdRef\.current === props\.project\.id\) return[\s\S]{0,120}cancelActiveRecordingRef\.current\(\)/)
  assert.match(bar, /ariaLabel=\{t\('Open project'\)\}[\s\S]{0,120}disabled=\{anyRecording \|\| recordBusy\}/)
  assert.match(bar, /onLoopBoundary: \(endTicks: number\) =>/)
  assert.match(bar, /latencyCompMsRef\.current \|\| 0/)

  assert.match(app, /if \(projectRef\.current\?\.id === deletedId && locallyDeletingProjectId\.current !== deletedId\) \{\s*stopPlaybackForProjectSwitch\(\)/)
  assert.match(app, /transportRecordingControllerRef\.current\?\.cancelActiveRecording\(\)/)
  assert.match(app, /const boundaryEndTicks = pendingLoopRestart\.current\.endTicks[\s\S]{0,300}transportRecordingControllerRef\.current\?\.onLoopBoundary\(boundaryEndTicks\)/)
  assert.match(app, /transportRecordingControllerRef\.current\?\.onLoopBoundary\(activeLoop\.end\)/)
  assert.match(app, /playback\.current\.pendingSeekTicks = restartTicks\s*playback\.current\.startTicks = restartTicks\s*playback\.current\.startMs = performance\.now\(\)/)
  assert.match(app, /if \(message\.type === 'sync_request'\) \{[\s\S]{0,600}postCurrentMixerLevels\(\)/)
  assert.match(app, /publishLevels\(performance\.now\(\), true\)/)

  assert.doesNotMatch(sub, /\} else if \(b && !l && r\) \{\s*if \(!sameJsonValue\(r, b\)\) \{\s*conflicts\.push\(`\$\{prefix\}\[\$\{id\}\]`\)\s*merged\.push\(clone\(l \?\? r\)\)/)
  assert.match(sub, /if \(transportRef\.current\.playing && performance\.now\(\) - synced\.at > 2500\) return emptySyncedLoudnessReading\(\)/)
})

test('TransportBar portals LatencyCalibrationWizard to document.body and .error-banner.global sits above studio dock and drawer (H4-1, H4-2)', () => {
  const bar = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  const css = readFileSync(join(frontendDir, 'src/styles.css'), 'utf-8')

  assert.match(bar, /createPortal\(\s*<LatencyCalibrationWizard[\s\S]{0,350}document\.body,?\s*\)/)
  const bannerMatch = css.match(/\.error-banner\.global \{[^}]*z-index:\s*(\d+)/)
  assert.ok(bannerMatch, 'expected .error-banner.global z-index rule')
  assert.ok(Number(bannerMatch[1]) >= 120, `expected .error-banner.global z-index >= 120, got ${bannerMatch[1]}`)
})

test('App undo/redo use synchronous pastRef/futureRef and ArrangementView skips mid-drag range-move autosave', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')

  assert.match(app, /const currentPast = pastRef\.current/)
  assert.match(app, /const currentFuture = futureRef\.current/)
  assert.match(arr, /drag\.kind === 'range-move' \|\| drag\.kind === 'stretch-right'/)
})

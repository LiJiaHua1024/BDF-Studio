import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('App fixes solo gating, async project-switch guards, virtual MIDI keyup guards, and auto-flush (W15-D1-01/02/03, W15-D2-01)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  const video = readFileSync(join(frontendDir, 'src/components/VideoLane.tsx'), 'utf-8')

  // W15-D1-01: schedulePlayback solo checks all targetProject.tracks, not just rendered tracks
  assert.match(app, /const anySolo = targetProject\.tracks\.some\(track => track\.solo\) \|\| Boolean\(targetProject\.video_track\?\.solo\)/)

  // W15-D1-02: adoptServerProject and async project mutators guard against project switch
  assert.match(app, /const adoptServerProject = useCallback\(\(serverProject: Project, undoBase\?: Project\): boolean => \{\s*if \(projectRef\.current && projectRef\.current\.id !== serverProject\.id\) \{\s*return false\s*\}/)
  const epochChecks = app.match(/if \(projectRef\.current\?\.id !== latest\.id \|\| activeProjectEpochRef\.current !== epoch\) return/g) || []
  assert.equal(epochChecks.length, 5, 'createVocalDoubles, createHarmony, freezeTrack, unfreezeTrack, and bounceInPlace must check project/epoch after await')
  const videoChecks = video.match(/if \(projectRef\.current\.id !== targetProjectId\) return/g) || []
  assert.equal(videoChecks.length, 9, 'VideoLane async handlers must check targetProjectId before and after await')

  // W15-D1-03: virtual keyboard onKeyUp respects editable/IME/capture/modifier guards
  assert.match(app, /const onKeyUp = \(event: KeyboardEvent\) => \{\s*const key = event\.key\.toLowerCase\(\)\s*const activePitch = virtualKeysDownRef\.current\.get\(key\)[\s\S]{0,480}if \(!virtualKeyboardActive \|\| isImeComposing\(event\) \|\| editableTarget\(event\) \|\| isShortcutCaptureEvent\(event\) \|\| event\.ctrlKey \|\| event\.metaKey \|\| event\.altKey\) return/)

  // W15-D2-01: updateProject and beginTransaction flush open transactions rather than overwriting or inverting
  assert.match(app, /const updateProject = useCallback\(\([\s\S]{0,120}if \(!transient && transactionBase\.current !== null\) \{\s*endTransactionRef\.current\(\)\s*\}/)
  assert.match(app, /const beginTransaction = useCallback\(\(explicitBase\?: Project\) => \{\s*if \(transactionBase\.current !== null\) \{\s*endTransactionRef\.current\(\)\s*\}/)
})

test('PianoRoll flushes open anchor session on external pointerdown and toolbar/menu actions (W15-D2-01)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  const flushCalls = src.match(/flushPersistentTransactions\(\)/g) || []
  assert.ok(flushCalls.length >= 23, `Expected >=23 flushPersistentTransactions() calls including toolbar/menu helpers, found ${flushCalls.length}`)
  assert.match(src, /const onExternalPointerDown = \(event: PointerEvent\) => \{\s*if \(!anchorSessionRef\.current\) return\s*const target = event\.target as Node \| null\s*if \(target && canvasRef\.current\?\.contains\(target\)\) return\s*endAnchorSessionRef\.current\(\)\s*\}/)
})

test('GeneralMidiEditor guards controller double-click by tool and clears suppressSelectDoubleClickRef (W15-D2-02, W15-D2-03)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/GeneralMidiEditor.tsx'), 'utf-8')
  assert.match(src, /function onPointerDown\(event: React\.PointerEvent\) \{\s*if \(!clip\) return\s*suppressSelectDoubleClickRef\.current = false/)
  assert.match(src, /if \(pos && currentDrag\.mode === 'create'\) \{\s*const moved = Math\.hypot\(pos\.x - currentDrag\.startX, pos\.y - currentDrag\.startY\) > 3\s*if \(moved\) suppressSelectDoubleClickRef\.current = false\s*\}/)
  assert.match(src, /function onPointerCancel\(event: React\.PointerEvent\) \{\s*rightPressRef\.current = null(?:\s*emptyGridClickRef\.current = null)?\s*suppressSelectDoubleClickRef\.current = false/)
  assert.match(src, /const lane = controlLanes\[controlLaneIndex\]\s*if \(!lane \|\| lane\.key === 'velocity' \|\| tool !== 'select'\) return/)
})

test('AutomationLane supports Delete key range removal and zoom-aware erase tolerance (W15-D2-04, W15-D2-05)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')
  assert.match(src, /const eraseToleranceTicks = Math\.max\(35, Math\.ceil\(\(10 \/ Math\.max\(1, props\.timeline\.pxPerBeat\)\) \* ppq\)\)/)
  assert.match(src, /if \(matchesShortcut\(event, 'arrangement\.delete'\) \|\| matchesShortcut\(event, 'piano\.delete'\)\) \{\s*deleteAutomationSelection\(\)\s*event\.preventDefault\(\)\s*event\.stopImmediatePropagation\(\)\s*\}/)
})

test('ArrangementView excludes stale-frozen tracks from range selection/mutation and avoids raw requestedTrackDelta (W15-D3-01, W15-D3-02)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  assert.match(src, /function selectWholeClipRange[\s\S]{0,200}if \(!track \|\| track\.frozen\) return/)
  assert.match(src, /return track && track\.type !== 'vocal' && !track\.frozen/)
  assert.match(src, /if \(!track\.frozen && !frozenSourceHidden\(track\)\)/)
  assert.match(src, /if \(!track \|\| track\.frozen\) continue/)
  assert.match(src, /if \(remapped\.length > 0\) \{\s*setRangeSelection\(/)
  assert.match(src, /const appliedDelta = requestedTrackDelta >= 0\s*\?\s*Math\.max\(audio\.trackDelta, midi\.trackDelta, vocal\.trackDelta\)\s*:\s*Math\.min\(audio\.trackDelta, midi\.trackDelta, vocal\.trackDelta\)/)
})

test('Panels, CSS layout, and zh-CN i18n fixes (W15-D4-01 through W15-D4-06)', () => {
  const flash = readFileSync(join(frontendDir, 'src/components/FlashScorePanel.tsx'), 'utf-8')
  const diag = readFileSync(join(frontendDir, 'src/components/SystemDiagnosticsPanel.tsx'), 'utf-8')
  const render = readFileSync(join(frontendDir, 'src/components/RenderPanel.tsx'), 'utf-8')
  const mixer = readFileSync(join(frontendDir, 'src/components/MixerPanel.tsx'), 'utf-8')
  const styles = readFileSync(join(frontendDir, 'src/styles.css'), 'utf-8')
  const modalsCss = readFileSync(join(frontendDir, 'src/styles/inspector-modals.css'), 'utf-8')
  const transportCss = readFileSync(join(frontendDir, 'src/styles/transport.css'), 'utf-8')
  const zhTracks = readFileSync(join(frontendDir, 'src/i18n/zhCN/tracksMixer.ts'), 'utf-8')

  // W15-D4-01: FlashScorePanel stop epoch bump and pause error recovery
  assert.match(flash, /const wasPaused = pausedRef\.current\s*const epoch = action === 'stop' \? \+\+sessionEpochRef\.current : sessionEpochRef\.current/)
  assert.match(flash, /if \(action === 'pause' && !wasPaused\) \{\s*pausedRef\.current = false\s*resumeAudioStream\(\)/)

  // W15-D4-02: Concurrent catalog tracking sets in SystemDiagnosticsPanel and RenderPanel
  assert.match(diag, /sfTrackedRef = useRef<Map<string, \{ graceTicks: number \}>>/)
  assert.match(diag, /dsTrackedRef = useRef<Map<string, \{ primaryGrace: number; vocoderGrace: number \}>>/)
  assert.match(render, /dsCatalogTrackedRef = useRef<Map<string, \{ primaryGrace: number; vocoderGrace: number \}>>/)

  // W15-D4-03 / D4-04: CSS fixes
  assert.match(styles, /\.unison-preset-row \{[^}]*grid-template-columns: minmax\(0, 1fr\) auto auto auto;/)
  assert.match(styles, /\.sample-row \{[^}]*display: flex;/)
  assert.match(modalsCss, /\.unison-preset-row button[\s\S]{0,400}white-space: nowrap;/)
  assert.match(transportCss, /\.recording-prefs-popover \{[^}]*max-height: calc\(100vh - 64px\);\s*overflow-y: auto;/)

  // W15-D4-05: FxLibraryModal empty-state condition on All tab
  assert.match(mixer, /\(\(showEffects && !showChains && visibleEffects\.length === 0\) \|\| \(tab === 'chains' && visibleChains\.length === 0\) \|\| \(tab === 'all' && visibleEffects\.length \+ visibleChains\.length === 0\)\)/)

  // W15-D4-06: zh-CN error strings present
  assert.match(zhTracks, /'Save failed; please retry saving before inserting a native plugin\.'/)
  assert.match(zhTracks, /'Save failed; could not sync latest arrangement edits before server operation'/)
  assert.match(zhTracks, /'Failed to save pending project changes before server operation'/)
})

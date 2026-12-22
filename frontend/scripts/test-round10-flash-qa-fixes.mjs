import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const frontendDir = fileURLToPath(new URL('..', import.meta.url))

const outDir = mkdtempSync(join(tmpdir(), 'bdf-round10-'))
let vocalAssist
try {
  execFileSync(
    process.execPath,
    [
      fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
      'src/vocalAssist.ts',
      '--outDir',
      outDir,
      '--module',
      'commonjs',
      '--target',
      'es2020',
      '--skipLibCheck',
      '--ignoreConfig',
    ],
    { cwd: frontendDir, stdio: 'inherit' },
  )
  vocalAssist = require(join(outDir, 'vocalAssist.js'))
} finally {
  rmSync(outDir, { recursive: true, force: true })
}

test('validateFlashForm accepts exact 0.08s duration minimum bound and rejects below 0.08s (W10-14)', () => {
  assert.equal(vocalAssist.validateFlashForm({ caption: 'pop vocal', duration: 0.08 }), '')
  assert.equal(vocalAssist.validateFlashForm({ caption: 'pop vocal', duration: 600 }), '')
  assert.equal(
    vocalAssist.validateFlashForm({ caption: 'pop vocal', duration: 0.079 }),
    'Duration override must be between 0.08 and 600 seconds',
  )
})

test('App guards rapid seekTransport and loop-restart fallback by generation and resets lastDirectEdit on undo/redo/resets (W10-01, W10-02)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.match(
    app,
    /const schedulePromise = schedulePlayback\(current, target\)\s*const seekGeneration = playback\.current\.generation\s*void schedulePromise\.then\(ok => \{\s*if \(!ok\) \{\s*if \(playback\.current\.generation !== seekGeneration\) return/,
  )
  assert.match(
    app,
    /const restartPromise = schedulePlayback\(current, restartTicks\)\s*const restartGeneration = playback\.current\.generation\s*void restartPromise\s*\.then\(ok => \{\s*if \(!ok\) \{\s*if \(playback\.current\.generation !== restartGeneration\) return/,
  )
  const resetMatches = app.match(/lastDirectEdit\.current = \{ key: '', time: 0 \}/g) || []
  assert.ok(resetMatches.length >= 10, `Expected lastDirectEdit reset across undo, redo, endTransaction, and project resets, found ${resetMatches.length}`)
})

test('SubWindowApp performs field-level merge for metadata, chord_track, render_job_awareness, and video_track.clip IDs with synchronous conflict clearing (W10-03)', () => {
  const sub = readFileSync(join(frontendDir, 'src/components/SubWindowApp.tsx'), 'utf-8')
  assert.match(sub, /if \(key === 'metadata' &&/)
  assert.match(sub, /if \(key === 'render_job_awareness' &&/)
  assert.match(sub, /if \(key === 'chord_track' &&/)
  assert.match(sub, /const sameClipId = Boolean\(bClip && lClip && rClip && bClip\.id && bClip\.id === lClip\.id && lClip\.id === rClip\.id\)/)
  assert.match(sub, /const updateCrossWindowConflict = useCallback\(/)
  assert.equal((sub.match(/\bsetCrossWindowConflict\(/g) || []).length, 1, 'All conflict updates should flow through updateCrossWindowConflict')
})

test('Frontend media loaders use authedFetch instead of raw fetch outside api.ts (W10-04)', () => {
  const enhancerAB = readFileSync(join(frontendDir, 'src/enhancerAB.ts'), 'utf-8')
  const handoff = readFileSync(join(frontendDir, 'src/components/HandoffPanel.tsx'), 'utf-8')
  assert.match(enhancerAB, /import \{ authedFetch \} from '\.\/api'/)
  assert.doesNotMatch(enhancerAB, /\bfetch\(/)
  assert.match(handoff, /authedFetch\(api\.handoffFileUrl\(item\.path\)\)/)
  assert.doesNotMatch(handoff, /(^|[^.\w])fetch\(/)
})

test('AutomationLane cleans up global pointer transaction cleanly and checks primary button (W10-06)', () => {
  const lane = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')
  assert.match(lane, /const startGlobalPointerTx = useCallback\(\(event: React\.PointerEvent\) => \{\s*if \(event\.button !== 0\) return/)
  assert.match(lane, /const finishGlobalPointerTx = useCallback\(\(\) => \{[\s\S]{0,220}endTransactionRef\.current\(\)/)
  assert.match(lane, /finishGlobalPointerTx\(\)\s*finishBreathPointerTx\(\)/)
  assert.match(lane, /onPointerDown=\{startGlobalPointerTx\}/)
  assert.match(lane, /onCommit=\{finishGlobalPointerTx\}/)
})

test('TransportBar, ArrangementView, and MixerPanel use text decimal draft inputs backed by matching CSS selectors (W10-07, W10-08, W10-09)', () => {
  const tb = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  assert.match(tb, /function commitBpmDraft\(\)/)
  assert.match(tb, /type="text"\s*inputMode="decimal"\s*aria-label=\{t\('Tempo BPM'\)\}/)

  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  assert.match(arr, /key=\{`panel-gain-\$\{clip\.id\}`\}\s*type="text"\s*inputMode="decimal"/)
  assert.match(arr, /key=\{`panel-pitch-\$\{clip\.id\}`\}\s*ref=\{pitchShiftInputRef\}\s*type="text"\s*inputMode="decimal"/)
  assert.match(arr, /key=\{`panel-formant-\$\{clip\.id\}`\}\s*ref=\{formantShiftInputRef\}\s*type="text"\s*inputMode="decimal"/)

  const mixer = readFileSync(join(frontendDir, 'src/components/MixerPanel.tsx'), 'utf-8')
  const draftInput = readFileSync(join(frontendDir, 'src/components/daw/DraftNumberInput.tsx'), 'utf-8')
  assert.match(draftInput, /export function DraftNumberInput\(/)
  assert.match(mixer, /<DraftNumberInput[\s\S]{0,160}ariaLabel=\{t\(`\$\{band\} frequency`\)\}/)
  assert.match(mixer, /<DraftNumberInput[\s\S]{0,160}ariaLabel=\{t\('mid Q'\)\}/)
  assert.match(mixer, /<DraftNumberInput[\s\S]{0,160}ariaLabel=\{`\$\{label\} value`\}/)

  const v2Css = readFileSync(join(frontendDir, 'src/styles/v2-studio.css'), 'utf-8')
  assert.match(v2Css, /\.v2-audio-inline-val input\[type="number"\],\s*\.v2-audio-inline-val input\[type="text"\]/)
  const baseCss = readFileSync(join(frontendDir, 'src/styles.css'), 'utf-8')
  assert.match(baseCss, /\.fx-band input\[type="number"\],\s*\.fx-band input\[type="text"\]/)
})

test('TrackList memo checks onAddTrack and SignatureLane guards boundary hysteresis during marker drags (W10-10, W10-11)', () => {
  const trackList = readFileSync(join(frontendDir, 'src/components/TrackList.tsx'), 'utf-8')
  assert.match(trackList, /prev\.onAddTrack === next\.onAddTrack/)

  const sig = readFileSync(join(frontendDir, 'src/components/SignatureLane.tsx'), 'utf-8')
  assert.match(sig, /blockedDirection: 'backward' \| 'forward'/)
  assert.match(sig, /if \(drag\.guard\.blockedDirection === 'backward' && targetBar < drag\.currentBar && tick >= drag\.guard\.crossedTick\)/)
  assert.match(sig, /if \(drag\.guard\.blockedDirection === 'forward' && targetBar > drag\.currentBar && tick <= drag\.guard\.crossedTick\)/)
})

test('FlashScorePanel suspends WebAudio on pause instead of dropping chunks and HandoffPanel keeps checkboxes enabled during blur saves (W10-12, W10-13)', () => {
  const flash = readFileSync(join(frontendDir, 'src/components/FlashScorePanel.tsx'), 'utf-8')
  assert.match(flash, /const pauseAudioStream = useCallback\(\(\) => \{\s*const ctx = audioCtxRef\.current\s*if \(ctx && ctx\.state === 'running'\)/)
  assert.match(flash, /const resumeAudioStream = useCallback\(\(\) => \{\s*const ctx = audioCtxRef\.current\s*if \(ctx && ctx\.state === 'suspended'\)/)
  assert.match(flash, /if \(action === 'pause'\) \{\s*pausedRef\.current = true\s*pauseAudioStream\(\)/)
  assert.match(flash, /if \(!isPaused\) \{\s*while \(availableFramesRef\.current > fetchedFramesRef\.current/)

  const handoff = readFileSync(join(frontendDir, 'src/components/HandoffPanel.tsx'), 'utf-8')
  assert.match(handoff, /void applyDirectory\(directoryDraft, \{ lockControls: false \}\)/)
  assert.match(handoff, /setBusy\(current => \(!current \|\| current === 'settings' \|\| current === 'directory' \? \(lockControls \? 'settings' : 'directory'\) : current\)\)/)
  assert.match(handoff, /const queued = settingsQueueRef\.current/)
})

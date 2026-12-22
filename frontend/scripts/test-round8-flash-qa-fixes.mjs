import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('PianoRoll clears only true beginTransaction async sequences, clamps vertical zoom rowHeight/pitchForY, and skips hidden folded notes on Tab lyric commit (H1-1, H1-4, H1-5)', () => {
  const pr = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')

  const assignMatches = [...pr.matchAll(/asyncTxSeqRef\.current = reqSeq/g)]
  assert.equal(assignMatches.length, 3, 'Only the 3 beginTransaction async actions should set asyncTxSeqRef')
  for (const fnName of ['applyPronunciationCandidate', 'applyPhonemeOverride', 'resetPhonemes']) {
    const start = pr.indexOf(`async function ${fnName}`)
    assert.ok(start >= 0, `Missing ${fnName}`)
    const block = pr.slice(start, start + 1400)
    assert.doesNotMatch(block, /asyncTxSeqRef\.current/, `${fnName} must not set asyncTxSeqRef without beginTransaction`)
  }

  assert.match(pr, /function withClampedRowHeight\(current: \{ topPitch: number; rowHeight: number \}, nextRowHeight: number\)/)
  assert.match(pr, /if \(!folded\) return Math\.max\(MIN_PITCH, Math\.min\(MAX_PITCH, view\.topPitch - Math\.floor\(\(y - RULER_HEIGHT\) \/ view\.rowHeight\)\)\)/)
  assert.match(pr, /setView\(v => withClampedRowHeight\(v, v\.rowHeight \* factor\)\)/)
  assert.match(pr, /setView\(v => withClampedRowHeight\(v, value\)\)/)

  const commitStart = pr.indexOf('function commitLyric(')
  assert.ok(commitStart >= 0)
  const commitBlock = pr.slice(commitStart, commitStart + 3500)
  assert.match(commitBlock, /\[\.\.\.editorNotes\]\.filter\(note => !folded \|\| folded\.includes\(note\.pitch\)\)/)
  assert.match(commitBlock, /batchLyricTokens\(value, editing\.note\.language \|\| props\.track\.language\)/)
  assert.match(commitBlock, /\[\.\.\.scoped\]\.filter\(item => !folded \|\| folded\.includes\(item\.pitch\)\)/)
  assert.match(commitBlock, /if \(Number\.isFinite\(rect\.y\)\)/)
})

test('GeneralMidiEditor and AutomationLane guard negative clip bounds and breath start ticks (H1-2, H1-3)', () => {
  const gme = readFileSync(join(frontendDir, 'src/components/GeneralMidiEditor.tsx'), 'utf-8')
  assert.match(gme, /const clampedTicks = Math\.max\(-minStart, Math\.min\(Math\.max\(0, clip\.duration_ticks - maxEnd\), deltaTicks\)\)/)
  assert.match(gme, /const maxRoom = Math\.max\(0, Math\.min\(\.\.\.selected\.map\(note => clip\.duration_ticks - \(note\.start_ticks \+ note\.duration_ticks\)\)\)\)/)
  assert.match(gme, /const deltaTicks = Math\.max\(-minimumTick, Math\.min\(Math\.max\(0, clip\.duration_ticks - maximumTick\), rawDeltaTicks\)\)/)
  assert.match(gme, /const clampedDeltaTicks = Math\.max\(-minStart, Math\.min\(Math\.max\(0, clip\.duration_ticks - maxEnd\), deltaTicks\)\)/)
  assert.match(gme, /const maxRoom = Math\.max\(0, Math\.min\(\.\.\.originals\.map\(note => clip\.duration_ticks - \(note\.start \+ note\.duration\)\)\)\)/)

  const lane = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')
  assert.match(lane, /const maxStart = Math\.max\(0, originalEnd - grid\)\s*breath\.start_ticks = Math\.max\(0, Math\.min\(snap\(breathDrag\.originalStart \+ deltaTicks\), maxStart\)\)/)
})

test('TempoLane reads single display limits independently and ArrangementView maps warped beat overlay times (H2-1, H2-2)', () => {
  const tempo = readFileSync(join(frontendDir, 'src/components/TempoLane.tsx'), 'utf-8')
  assert.match(tempo, /function readFiniteTempoLimit\(value: unknown\): number \| null/)
  assert.match(tempo, /\} else if \(rawMin !== null\) \{/)
  assert.match(tempo, /\} else if \(rawMax !== null\) \{/)

  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  assert.match(arr, /const liveBeatTimes = \(clip\.beat_times \|\| \[\]\)\.map\(time => warpTargetToEditorTime\(clip, remapPreviewTime\(time\)\)\)/)
  assert.match(arr, /const liveDownbeatTimes = \(clip\.downbeat_times \|\| \[\]\)\.map\(time => warpTargetToEditorTime\(clip, remapPreviewTime\(time\)\)\)/)
})

test('SubWindowApp invalidates stale Undo/Redo stacks on external updates and skips corrupt projects (H3-1, H3-3)', () => {
  const sub = readFileSync(join(frontendDir, 'src/components/SubWindowApp.tsx'), 'utf-8')
  assert.match(sub, /const markCleanServerSnapshot = useCallback\(\(snapshot: Project\) => \{[\s\S]{0,300}setPastMutations\(\[\]\)[\s\S]{0,80}setFutureMutations\(\[\]\)/)
  assert.match(sub, /recordServerSnapshot\(incoming\)\s*setPastMutations\(\[\]\)\s*setFutureMutations\(\[\]\)/)
  assert.match(sub, /recordServerSnapshot\(latestRemote\)\s*setPastMutations\(\[\]\)\s*setFutureMutations\(\[\]\)/)
  assert.match(sub, /recordServerSnapshot\(remoteSnapshot\)\s*setPastMutations\(\[\]\)\s*setFutureMutations\(\[\]\)/)
  assert.match(sub, /const openableProjects = list\.filter\(item => !item\.corrupt && item\.openable !== false\)/)
  assert.match(sub, /openableProjects\[0\]\?\.id/)
  assert.match(sub, /const flushPendingSave = useCallback\(async \(\) => \{/)
  assert.match(sub, /<VideoMonitor[\s\S]{0,400}onFlushSave=\{flushPendingSave\}/)
})

test('TransportBar and App block frozen track MIDI/audio recording and preserve frozen error on finishMidiRecording (H3-2)', () => {
  const tb = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.match(tb, /recordingTrackFrozen\?: boolean/)
  assert.match(tb, /if \(propsRef\.current\.recordingTrackFrozen\)/)
  assert.match(tb, /if \(propsRef\.current\.onMidiRecordToggle\?\.\(trackIdOverride, punch\) === false\) return/)
  assert.match(tb, /if \(props\.recordingTrackFrozen\) \{/)

  assert.match(app, /const targetTrackFrozen = Boolean\(sourceTrack\?\.frozen\)/)
  assert.match(app, /\} else if \(!targetTrackFrozen\) setError\(''\)/)
  assert.match(app, /if \(targetTrack\.frozen\) \{[\s\S]{0,180}return false[\s\S]{0,180}\}/)
  assert.match(app, /recordingTrackFrozen=\{Boolean\(recordingArmTrack\?\.frozen\)\}/)
})

test('Panels flush pending saves before mutating or committing server-side actions and ship zhCN translations (H4-1..H4-4)', () => {
  const enhancer = readFileSync(join(frontendDir, 'src/components/MusicEnhancerPanel.tsx'), 'utf-8')
  assert.match(enhancer, /const commit = async[\s\S]{0,360}props\.onFlushSave && !\(await props\.onFlushSave\(\)\)/)

  const soundPool = readFileSync(join(frontendDir, 'src/components/SoundPool.tsx'), 'utf-8')
  assert.match(soundPool, /onFlushSave\?: \(\) => Promise<boolean>/)
  assert.match(soundPool, /const place = useCallback[\s\S]{0,350}await props\.onFlushSave\(\)/)

  const renderPanel = readFileSync(join(frontendDir, 'src/components/RenderPanel.tsx'), 'utf-8')
  assert.match(renderPanel, /async function placeMedia\(item: MediaFile\)[\s\S]{0,450}await flushOrSaveProject\(props\.project/)
  assert.match(renderPanel, /async function importClipFile\([\s\S]{0,280}await flushOrSaveProject\(targetProject/)
  assert.match(renderPanel, /<SoundPool[\s\S]{0,600}onFlushSave=\{props\.onFlushSave\}/)

  const videoMonitor = readFileSync(join(frontendDir, 'src/components/VideoMonitor.tsx'), 'utf-8')
  assert.match(videoMonitor, /onFlushSave\?: \(\) => Promise<boolean>/)
  assert.match(videoMonitor, /async function createSession\(\)[\s\S]{0,260}await props\.onFlushSave\(\)/)
  assert.match(videoMonitor, /async function generateMusic\(\)[\s\S]{0,280}await props\.onFlushSave\(\)/)

  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.match(app, /<VideoMonitor[\s\S]{0,500}onFlushSave=\{flushPendingSave\}/)

  const addLayer = readFileSync(join(frontendDir, 'src/components/AddLayerPanel.tsx'), 'utf-8')
  assert.match(addLayer, /const commit = async[\s\S]{0,250}props\.onFlushSave && !\(await props\.onFlushSave\(\)\)/)

  const flash = readFileSync(join(frontendDir, 'src/components/FlashScorePanel.tsx'), 'utf-8')
  assert.match(flash, /const handleImport = async[\s\S]{0,300}await props\.onFlushSave\(\)/)

  const handoff = readFileSync(join(frontendDir, 'src/components/HandoffPanel.tsx'), 'utf-8')
  assert.match(handoff, /async function importIncomingAudio[\s\S]{0,250}props\.onFlushSave && !\(await props\.onFlushSave\(\)\)/)

  const zhShell = readFileSync(join(frontendDir, 'src/i18n/zhCN/shell.ts'), 'utf-8')
  assert.ok(zhShell.includes("'Please save the project before committing changes.':"))
  assert.ok(zhShell.includes("'Please save the project before importing.':"))
})

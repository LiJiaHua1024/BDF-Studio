import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W39-D1: App handles post-commit teardown in all 4 non-deferred schedulePlayback callers; SubWindowApp honors flushPendingSave return & guards polls', () => {
  const app = read('App.tsx')
  assert.equal(
    (app.match(/const ownTeardown = playback\.current\.lastFailedTeardownGen === playback\.current\.generation/g) || []).length,
    4,
  )
  assert.match(app, /if \(playback\.current\.generation !== seekGeneration && !ownTeardown\) return/)
  assert.match(app, /if \(\(playback\.current\.generation === rebuildGen && !playback\.current\.starting\) \|\| ownTeardown\)/)
  assert.match(app, /if \(\(playback\.current\.generation === resumeGen && !playback\.current\.starting\) \|\| ownTeardown\)/)
  assert.match(app, /if \(playback\.current\.generation !== restartGeneration && !ownTeardown\) return/)

  const sub = read('components/SubWindowApp.tsx')
  assert.match(sub, /const flushed = await flushPendingSaveRef\.current\(\)\.catch\(\(\) => false\)\s*\n\s*if \(!flushed\) \{/)
  assert.match(sub, /Please save or resolve conflicts on the current project before switching projects\./)
  assert.match(sub, /const jobsPollSeqRef = useRef\(0\)/)
  assert.match(sub, /const installPollSeqRef = useRef\(0\)/)
  assert.match(sub, /if \(active && jobsPollSeqRef\.current === seq\) setJobs\(list\)/)
  assert.match(sub, /if \(active && installPollSeqRef\.current === seq\) setInstallState\(state\)/)
})

test('W39-D2: PianoRoll mergeSelectedNotes & insertClipboardNotes; GeneralMidiEditor stale paste/refs/resize; AutomationLane paste guard', () => {
  const pr = read('components/PianoRoll.tsx')
  assert.match(pr, /const syncedProject = await api\.getProject\(reqProjectId\)\s*\n\s*if \(!isStillCurrent\(\)\) return\s*\n\s*props\.onSyncServerSnapshot\?\.\(syncedProject\)\s*\n\s*\} catch \{\}\s*\n\s*if \(!isStillCurrent\(\)\) return/)
  assert.match(pr, /const resolveScopeClipId = assignedClipIds\.size === 1 \? \(Array\.from\(assignedClipIds\)\[0\] \?\? ''\) : ''/)
  assert.match(pr, /resolveNoteOverlaps\(track, new Set\(newIds\), resolveScopeClipId\)/)

  const gm = read('components/GeneralMidiEditor.tsx')
  assert.equal((gm.match(/emptyGridClickRef\.current = null/g) || []).length >= 3, true)
  assert.equal((gm.match(/pendingAdditiveNoteRef\.current = null/g) || []).length >= 4, true)
  assert.equal((gm.match(/const reqSeq = \+\+pasteSeqRef\.current/g) || []).length, 3)
  assert.match(gm, /const ids = new Set\(selected\.map\(note => note\.id\)\)/)

  const auto = read('components/AutomationLane.tsx')
  assert.match(auto, /const pasteSeqRef = useRef\(0\)/)
  assert.match(auto, /const reqSeq = \+\+pasteSeqRef\.current/)
  assert.match(auto, /activePasteTargetRef\.current\.lane !== reqLane/)
})

test('W39-D3: TransportBar button-0 tempo pointerup; ArrangementView edge auto-scroll modifiers & vocal-range-move cancel pairing', () => {
  const tb = read('components/TransportBar.tsx')
  assert.match(tb, /function onTempoPointerUp\(event: React\.PointerEvent<HTMLInputElement>\) \{\s*\n\s*if \(event\.button !== 0\) return\s*\n\s*finishTempoDrag\(event\)\s*\n\s*\}/)
  assert.match(tb, /onPointerUp=\{onTempoPointerUp\}\s*\n\s*onPointerCancel=\{onTempoPointerCancel\}/)

  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /ctrlKey: Boolean\(event\.ctrlKey\), metaKey: Boolean\(event\.metaKey\)/)
  assert.match(arr, /onPointerMove\(\{ clientX, clientY, ctrlKey: Boolean\(ctrlKey\), metaKey: Boolean\(metaKey\) \} as React\.PointerEvent\)/)
  assert.match(arr, /if \(drag\.kind !== 'vocal-range-move'\) props\.endTransaction\(\)/)
})

test('W39-D4: SystemDiagnosticsPanel update-check & localInstall guards; FlashScorePanel controlSeqRef; RenderPanel libraryRefreshSeqRef', () => {
  const diag = read('components/SystemDiagnosticsPanel.tsx')
  assert.match(diag, /if \(cancelled \|\| !updateCheckActiveRef\.current \|\| updateCheckGenerationRef\.current !== generation\) return/)
  assert.match(diag, /const localInstallSeqRef = useRef\(0\)/)
  assert.match(diag, /if \(active && localInstallSeqRef\.current === seq\) setLocalInstall\(state\)/)

  const flash = read('components/FlashScorePanel.tsx')
  assert.match(flash, /const controlSeqRef = useRef\(0\)/)
  assert.match(flash, /if \(!isStale\(\) && controlSeqRef\.current === pollControlSeq && !\(pausedRef\.current && nextStatus === 'running'\)\)/)

  const rp = read('components/RenderPanel.tsx')
  assert.match(rp, /const libraryRefreshSeqRef = useRef\(0\)/)
  assert.match(rp, /const isFresh = \(\) => !disposed && mountedRef\.current && libraryRefreshSeqRef\.current === refreshSeq/)
  assert.equal((rp.match(/if \(isFresh\(\)\)/g) || []).length, 11)
})

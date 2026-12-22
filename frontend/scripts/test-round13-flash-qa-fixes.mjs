import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('App tracks local transaction API mutations and defers SSE reconciliation until endTransaction pushes past (W13-01)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.match(app, /const transactionLocalMutationRef = useRef\(false\)/)
  assert.match(
    app,
    /const clearTransactionState = \(\) => \{\s*transactionBase\.current = null\s*transactionLocalMutationRef\.current = false\s*\}/,
  )
  assert.match(
    app,
    /const reconcileIncomingSseProject = useCallback\(\(incoming: Project\) => \{[\s\S]{0,360}if \(\s*inFlightSaveRef\.current\s*\|\| api\.hasInFlightLocalProjectMutation\(\)\s*\|\| \(transactionBase\.current !== null && transactionLocalMutationRef\.current\)\s*\)/,
  )
  assert.match(
    app,
    /api\.subscribeLocalProjectMutation\(event => \{\s*if \(transactionBase\.current !== null && !event\.isSaveProject\) \{\s*transactionLocalMutationRef\.current = true\s*\}\s*if \(event\.phase !== 'end'\) return/,
  )
  assert.match(
    app,
    /const endTransaction = useCallback\(\(\) => \{\s*const base = transactionBase\.current\s*const current = projectRef\.current\s*clearTransactionState\(\)[\s\S]{0,420}setPast\(items => \[\.\.\.items\.slice\(-80\), base\]\)[\s\S]{0,480}const deferred = pendingSseProjectRef\.current\s*pendingSseProjectRef\.current = null[\s\S]{0,260}if \(undoTransactionSignature\(deferred\) === undoTransactionSignature\(current\)\) \{\s*recordServerSnapshot\(deferred\)/,
  )
})

test('App saveProjectNow stamps monotonic updated_at and skips stale metadata normalization after concurrent undo (W13-02)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.match(
    app,
    /pendingSseProjectRef\.current = null\s*toSave\.updated_at = Math\.max\(\s*Number\(toSave\.updated_at \|\| 0\),\s*Date\.now\(\) \/ 1000,\s*serverUpdatedAtRef\.current \+ 0\.001,\s*\)\s*const savedProject = await api\.saveProject\(toSave\)/,
  )
  assert.match(
    app,
    /if \(needsPostSaveMerge && localDirtySeqRef\.current !== seqAtExec\) \{\s*const postMerge = mergeCrossWindowProjects\(preMergeLocal, activeAfterSave, toSave\)/,
  )
  assert.match(
    app,
    /if \(localDirtySeqRef\.current === seqAtExec\) \{\s*const synced = syncServerNormalizedProjectMetadata\(syncSource, savedProject, \{\s*allowStructuralBoundsSync: true,\s*\}\)/,
  )
})

test('FlashScorePanel resumes session polling if handleRetake request rejects (W13-03)', () => {
  const panel = readFileSync(join(frontendDir, 'src/components/FlashScorePanel.tsx'), 'utf-8')
  assert.match(
    panel,
    /} catch \(error\) \{\s*if \(activeProjectIdRef\.current === targetProjectId && sessionEpochRef\.current === epoch\) \{\s*setSessionError\(responseErrorMessage\(error\)\)\s*setSessionPollNonce\(count => count \+ 1\)\s*\}\s*\}/,
  )
})

test('App recognizes fresh frozen audio_clip_id exclusively as audio clip editor candidate (W13-04)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.match(
    app,
    /const frozenAudioClipId = \(track: Track\) => \(\s*project && frozenTrackIsFresh\(project, track\) \? track\.frozen\?\.audio_clip_id : undefined\s*\)/,
  )
  assert.match(
    app,
    /const isAudioTrack = track\.type === 'audio' \|\| track\.type === 'accompaniment'\s*const isFreshFrozenClip = Boolean\(frozenAudioClipId\(track\) && frozenAudioClipId\(track\) === clipId\)\s*if \(!isAudioTrack && !isFreshFrozenClip\) return undefined/,
  )
  assert.match(
    app,
    /const isAudioTrack = track\.type === 'audio' \|\| track\.type === 'accompaniment'\s*const freshFrozenClipId = frozenAudioClipId\(track\)\s*if \(isAudioTrack \|\| freshFrozenClipId\) \{[\s\S]{0,450}\} else if \(track\.type === 'midi' \|\| track\.type === 'ai_instrument'\)/,
  )
})

test('ArrangementView locks clip-mutating Audio Clip Editor controls and shortcuts when track is frozen (W13-05)', () => {
  const view = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  assert.match(view, /const isTrackFrozen = \(trackId: string\) => Boolean\(props\.project\.tracks\.find\(item => item\.id === trackId\)\?\.frozen\)/)
  for (const fn of [
    'processClip',
    'applyWarp',
    'deleteSelectedWarpMarkers',
    'insertWarpMarker',
    'addSuggestedWarpMarker',
    'removeWarpMarker',
    'applyManualClipBpm',
    'pitchShiftFromInput',
    'formantShiftFromInput',
    'timeStretchFromInput',
    'updateClipGain',
  ]) {
    assert.match(
      view,
      new RegExp(`function ${fn}\\([\\s\\S]{0,320}isTrackFrozen\\(`),
      `Expected ${fn} to guard against frozen tracks`,
    )
  }
  assert.match(view, /const trackFrozen = Boolean\(track\.frozen\)\s*const clipLocked = busy \|\| trackFrozen/)
  assert.match(view, /\{!trackFrozen && trimStartX >= -1/)
  assert.match(view, /\{!trackFrozen && clipEditorMenu &&/)
  assert.match(view, /ariaLabel=\{t\('Warp mode'\)\}/)
  assert.match(view, /className="v2-audio-analyze-btn"\s+disabled=\{clipLocked\}/)
})

test('TransportBar reverts live-edited Tempo BPM on Escape without blur commit race while preserving live 1..360 clamp (W13-06)', () => {
  const tb = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  assert.match(tb, /const bpmEditBaselineRef = useRef<number \| null>\(null\)/)
  assert.match(tb, /const skipNextBpmBlurCommitRef = useRef\(false\)/)
  assert.match(
    tb,
    /if \(event\.key === 'Escape'\) \{\s*event\.preventDefault\(\)\s*event\.stopPropagation\(\)\s*skipNextBpmBlurCommitRef\.current = true\s*const baseline = bpmEditBaselineRef\.current\s*bpmEditBaselineRef\.current = null\s*if \(bpmDraft !== null && baseline !== null\) \{\s*props\.onBpmChange\(baseline\)\s*\}\s*setBpmDraft\(null\)\s*event\.currentTarget\.blur\(\)/,
  )
  assert.match(
    tb,
    /if \(raw\.trim\(\) === ''\) return[\s\S]{0,280}if \(Number\.isFinite\(value\)\) \{\s*props\.onBpmChange\(Math\.max\(1, Math\.min\(360, value\)\)\)\s*\}/,
  )
})

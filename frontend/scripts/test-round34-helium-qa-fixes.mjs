import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W34-D1: App updateProjectOrganization merges only patched keys, toggleInputMonitor cleans up on throw, schedulePlayback guards past-end seeks', () => {
  const app = read('App.tsx')
  assert.match(app, /for \(const key of \['pinned', 'tags', 'folders'\] as const\)/)
  assert.match(app, /if \(meterOwner\) \{\s*\n\s*try \{ unregisterCompressorMeters\(meterOwner\) \} catch \{\}/)
  assert.match(app, /if \(audioOffset >= 0 && audioOffset < item\.buffer\.duration\)/)
  assert.match(app, /else if \(localOffset < 0 && sourceOffsetSeconds < item\.buffer\.duration\)/)
  assert.match(app, /if \(scheduled\) nextSources\.push\(source\)\s*\n\s*else \{ try \{ source\.disconnect\(\) \} catch \{\} \}/)
})

test('W34-D2: GeneralMidiEditor blur deferral uses activeControlKey & button scoping, AutomationLane drag guard ordering, PianoRoll clamp-first & left-button guard', () => {
  const gm = read('components/GeneralMidiEditor.tsx')
  assert.equal((gm.match(/const keyChanged = `cc\$\{nextCc\}` !== activeControlKey/g) || []).length, 2)
  assert.match(gm, /if \(event\.button !== 0\) \{\s*\n\s*if \(!dragRef\.current && !controlDragRef\.current && !controlMarqueeRef\.current && !noteMarqueeRef\.current && event\.buttons === 0\) \{\s*\n\s*releasePointerCaptureSafe\(event\.pointerId\)\s*\n\s*\}\s*\n\s*return\s*\n\s*\}/)
  assert.match(gm, /if \(controlDragRef\.current && controlDragRef\.current\.mode !== 'erase'\)/)

  const auto = read('components/AutomationLane.tsx')
  assert.match(auto, /if \(pos\.x < KEY_WIDTH\) return\s*\n\s*if \(canvasPointerTxRef\.current \|\| selectionDragRef\.current/)
  assert.match(auto, /for \(const note of \[\.\.\.track\.notes\]\.sort\(\(a, b\) => a\.start_ticks - b\.start_ticks \|\| a\.pitch - b\.pitch\)\)/)

  const pr = read('components/PianoRoll.tsx')
  assert.match(pr, /const ticks = clipBounds \? Math\.max\(clipBounds\.start, Math\.min\(clipBounds\.end, rawTicks\)\) : rawTicks\s*\n\s*const occupyingNote = editorNotes\.find\(item => ticks >= item\.start_ticks/)
  assert.match(pr, /if \(event\.button !== 0\) return\s*\n\s*if \(hasActivePianoDrag\(\)\) return/)
  assert.match(pr, /function hasActivePianoDrag\(\) \{[\s\S]{0,200}pitchStrokeRef\.current[\s\S]{0,200}pitchEraseRef\.current[\s\S]{0,200}fixedStrokeRef\.current/)
})

test('W34-D3: ArrangementView re-sorts dragged vocal notes and clamps fade ratio before zoom multiply', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /if \(original !== undefined\) note\.start_ticks = original \+ allowedDelta\s*\n\s*\}\s*\n\s*track\.notes\.sort/)
  assert.match(arr, /width: `\$\{Math\.min\(1, Math\.max\(0, clip\.fade_in_ticks \|\| 0\) \/ Math\.max\(1, clip\.duration_ticks \|\| 1\)\) \* \(visibleSeconds \/ Math\.max\(0\.001, editorBounds\.span\)\) \* 100\}%`/)
  assert.doesNotMatch(arr, /Math\.min\(50, \(\(clip\.fade_in_ticks/)
})

test('W34-D4: FlashScore statusLoadingSeqRef, RenderPanel convertCorrectedClipToMidi busy cleanup, HandoffPanel & SystemDiagnosticsPanel status seq guards', () => {
  const flash = read('components/FlashScorePanel.tsx')
  assert.match(flash, /const statusLoadingSeqRef = useRef\(0\)/)
  assert.match(flash, /if \(statusLoadingSeqRef\.current === loadingSeq\) setStatusLoading\(false\)/)
  assert.match(flash, /if \(statusSeqRef\.current === statusSeq && activeProjectIdRef\.current === targetProjectId && sessionEpochRef\.current === targetEpoch\)/)

  const rp = read('components/RenderPanel.tsx')
  assert.match(rp, /if \(!isCurrentTx\(\)\) \{\s*\n\s*if \(isCurrent\(\)\) setBusy\(null\)\s*\n\s*return\s*\n\s*\}/)

  const handoff = read('components/HandoffPanel.tsx')
  assert.match(handoff, /const statusSeqRef = useRef\(0\)/)
  assert.match(handoff, /if \(mountedRef\.current && statusSeqRef\.current === statusSeq\)/)

  const diag = read('components/SystemDiagnosticsPanel.tsx')
  assert.match(diag, /const flashStatusSeqRef = useRef\(0\)/)
  assert.match(diag, /const soulxWorkerSeqRef = useRef\(0\)/)
  assert.match(diag, /if \(mountedRef\.current && flashStatusSeqRef\.current === flashSeq\)/)
  assert.match(diag, /if \(mountedRef\.current && soulxWorkerSeqRef\.current === workerSeq\)/)
})

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('VideoLane captures pre-mutation undoBase snapshot before async adopt calls (W14-D1-01)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/VideoLane.tsx'), 'utf-8')
  assert.match(src, /onProjectAdopted\(project: Project, undoBase\?: Project\): boolean \| void/)
  assert.match(src, /const projectRef = useRef\(props\.project\)\s*projectRef\.current = props\.project/)
  const matches = src.match(/const undoBase = JSON\.parse\(JSON\.stringify\(projectRef\.current\)\) as Project[\s\S]{0,450}props\.onProjectAdopted\(result\.project, undoBase\)/g) || []
  assert.equal(matches.length, 4, 'importVideo, replaceVideo, detachAudio, and reattachAudio should all pass undoBase')
})

test('PianoRoll flushes persistent anchor/vibrato transactions before inner edits or shortcuts (W14-D2-01)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  assert.match(
    src,
    /function flushPersistentTransactions\(\) \{\s*if \(anchorSessionRef\.current\) endAnchorSession\(\)\s*if \(vibratoTransactionOpenRef\.current\) closeVibratoEditor\(\)\s*\}/,
  )
  const flushCalls = src.match(/flushPersistentTransactions\(\)/g) || []
  assert.ok(flushCalls.length >= 14, `Expected >=14 flushPersistentTransactions() guards across handlers/shortcuts, found ${flushCalls.length}`)
  assert.match(src, /if \(anchorSessionRef\.current\) endAnchorSession\(\)\s*if \(!vibratoTransactionOpenRef\.current\) \{/)
  assert.match(src, /if \(event\.key === 'Escape' && vibratoTransactionOpenRef\.current\) \{\s*event\.preventDefault\(\)\s*closeVibratoEditor\(\)\s*return\s*\}/)
})

test('Top lanes redraw immediately on non-piano-roll horizontal wheel without desyncing refs (W14-D3-01)', () => {
  for (const [file, selfId] of [
    ['src/components/ArrangementView.tsx', 'arrangement'],
    ['src/components/TempoLane.tsx', 'tempo'],
    ['src/components/SignatureLane.tsx', 'signature'],
    ['src/components/ChordLane.tsx', 'chord'],
  ]) {
    const src = readFileSync(join(frontendDir, file), 'utf-8')
    assert.match(
      src,
      new RegExp(`subscribeTimelineScroll\\(\\(nextScroll, sourceId\\) => \\{\\s*if \\(sourceId === 'piano-roll'\\) return[\\s\\S]{0,120}drawRef\\.current\\(\\)`),
      `Expected ${file} (${selfId}) to skip only piano-roll high-fps ticks and redraw unconditionally otherwise`,
    )
  }
  for (const [file, selfId] of [
    ['src/components/PianoRoll.tsx', 'piano-roll'],
    ['src/components/GeneralMidiEditor.tsx', 'gm-editor'],
    ['src/components/AutomationLane.tsx', 'automation'],
  ]) {
    const src = readFileSync(join(frontendDir, file), 'utf-8')
    assert.match(
      src,
      new RegExp(`subscribeTimelineScroll\\(\\(nextScroll, sourceId\\) => \\{\\s*if \\(sourceId && sourceId !== '${selfId}'\\) return[\\s\\S]{0,320}drawRef\\.current\\(\\)`),
      `Expected ${file} to ignore non-${selfId} intermediate rAF ticks before mutating scrollTicksRef`,
    )
  }
})

test('ArrangementView moves and transfers in-span breaths when dragging vocal clips (W14-D3-02)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  assert.match(src, /breathOriginals\?: Record<string, number>/)
  assert.match(
    src,
    /const breathOriginals: Record<string, number> = \{\}\s*const vocalClipEnd = vocalClip\.start_ticks \+ vocalClip\.duration_ticks\s*for \(const breath of track\.breaths \|\| \[\]\)/,
  )
  assert.match(
    src,
    /const movingBreaths = \(sourceTrack\.breaths \|\| \[\]\)\.filter\(breath => breathIds\.has\(breath\.id\)\)/,
  )
  assert.match(
    src,
    /for \(const breath of destination\.breaths \|\| \[\]\) \{\s*if \(breathIds\.has\(breath\.id\)\) breath\.start_ticks = Math\.max\(0, \(drag\.breathOriginals\?\.\[breath\.id\] \?\? breath\.start_ticks\) \+ allowedDelta\)/,
  )
})

test('FlashScorePanel isolates paused/retaking session state until new session resolves cleanly (W14-D4-01)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/FlashScorePanel.tsx'), 'utf-8')
  assert.match(src, /disabled=\{(?:Boolean\(status && !status\.available\) \|\| )?submitting \|\| retaking \|\| importing \|\| sessionStatus === 'queued' \|\| sessionStatus === 'running'\}/)
  assert.match(
    src,
    /const startGeneration = async \(\) => \{[\s\S]{0,550}const epoch = \+\+sessionEpochRef\.current\s*const submitSeq = \+\+submittingSeqRef\.current\s*pollInFlightRef\.current = false\s*stopAudioStream\(\)/,
  )
  assert.match(
    src,
    /if \(!sid\) throw new Error\(t\('ACE Music Flash did not return a session ID'\)\)\s*seenSeqRef\.current = 0\s*fetchedFramesRef\.current = 0\s*availableFramesRef\.current = 0\s*setRenderedSeconds\(0\)[\s\S]{0,360}setSessionPollNonce\(count => count \+ 1\)/,
  )
})

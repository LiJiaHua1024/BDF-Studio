import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('App.tsx orders vocal guide preview envelope ramps monotonically and keeps playback context awake when monitoring is active (W19-D1-01, W19-D1-02)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')

  // W19-D1-01: vocal guide preview envelope avoids decay after release on short notes (< 55ms)
  assert.match(app, /const releaseStart = Math\.max\(start \+ 0\.018, Math\.min\(stop - 0\.01, entry\.endClock - 0\.015\)\)/)
  assert.match(app, /const attackEnd = Math\.min\(start \+ 0\.014, start \+ \(releaseStart - start\) \* 0\.5\)/)
  assert.match(app, /const decayStart = start \+ 0\.04\s*noteGain\.gain\.setValueAtTime\(0\.0001, start\)\s*noteGain\.gain\.exponentialRampToValueAtTime\(velocityGain, attackEnd\)\s*if \(decayStart < releaseStart - 0\.002\)/)

  for (const durationSec of [0.004, 0.02, 0.04, 0.054, 0.06, 0.8]) {
    const start = 1.0
    const endClock = start + durationSec
    const stop = Math.max(start + 0.03, endClock + 0.06)
    const releaseStart = Math.max(start + 0.018, Math.min(stop - 0.01, endClock - 0.015))
    const attackEnd = Math.min(start + 0.014, start + (releaseStart - start) * 0.5)
    const decayStart = start + 0.04
    assert.ok(attackEnd > start, `attackEnd must be > start for guide duration ${durationSec}s`)
    assert.ok(releaseStart > attackEnd, `releaseStart must be > attackEnd for guide duration ${durationSec}s`)
    assert.ok(stop > releaseStart, `stop must be > releaseStart for guide duration ${durationSec}s`)
    if (decayStart < releaseStart - 0.002) {
      assert.ok(decayStart > attackEnd && decayStart < releaseStart, `decayStart must lie strictly between attackEnd and releaseStart for ${durationSec}s`)
    }
  }

  // W19-D1-02: pausing playback does not suspend sharedPlaybackContext while live audio input monitors are running
  assert.match(app, /if \(!inputMonitorGraphsRef\.current\.size\) suspendSharedPlaybackContext\(\)/)
})

test('PianoRoll, GeneralMidiEditor, and AutomationLane block frozen-track edits cleanly without corrupting UI state (W19-D2-01..03)', () => {
  const piano = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  const gm = readFileSync(join(frontendDir, 'src/components/GeneralMidiEditor.tsx'), 'utf-8')
  const auto = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')

  // W19-D2-01: PianoRoll frozen guards on note create/erase/drag/batch lyrics/clipboard/melisma/split/merge/delete/phonemes/AI
  assert.match(piano, /const isTrackFrozen = Boolean\(props\.track\?\.frozen\)/)
  assert.match(piano, /function applyBatchLyrics\(\) \{\s*if \(!batchLyricEditor \|\| !props\.track\) return\s*if \(isTrackFrozen\)/)
  assert.match(piano, /function insertClipboardNotes\([^)]*\) \{\s*if \(!clipboard\.length \|\| !props\.track\) return false\s*if \(isTrackFrozen\)/)
  assert.match(piano, /function deleteSelection\(\) \{\s*if \(!selectedNoteIds\.length\) return\s*if \(isTrackFrozen\)/)
  assert.match(piano, /async function finalizeMelismaGesture\(\) \{\s*const gesture = melismaGestureRef\.current\s*if \(!gesture \|\| !props\.track\) return\s*if \(props\.track\.frozen\)/)
  assert.match(piano, /async function splitNoteAtTick\([^)]*\) \{\s*if \(!props\.track\) return\s*if \(props\.track\.frozen\)/)
  assert.match(piano, /async function mergeSelectedNotes\(\) \{\s*if \(!props\.track \|\| selectedNoteIds\.length < 2\) return\s*if \(props\.track\.frozen\)/)
  assert.match(piano, /async function applyPronunciationCandidate[\s\S]{0,160}if \(props\.track\.frozen\)/)
  assert.match(piano, /async function applyPhonemeOverride[\s\S]{0,160}if \(props\.track\.frozen\)/)
  assert.match(piano, /async function resetPhonemes[\s\S]{0,160}if \(props\.track\.frozen\)/)
  assert.match(piano, /async function syncAiPhonemes[\s\S]{0,180}if \(props\.track\.frozen\)/)
  assert.match(piano, /async function bakeOrRecalcAiPitch[\s\S]{0,180}if \(!recalculate && props\.track\.frozen\)/)

  // W19-D2-02: GeneralMidiEditor frozen guards on paste, duplicate, delete, controller erase/draw, and note create/erase
  assert.match(gm, /const isTrackFrozen = Boolean\(props\.track\?\.frozen\)/)
  assert.match(gm, /function notePasteProblem[\s\S]{0,320}if \(isTrackFrozen\) return frozenMessage\(\)/)
  assert.match(gm, /function duplicateNotesProblem[\s\S]{0,160}if \(isTrackFrozen\) return frozenMessage\(\)/)
  assert.match(gm, /function deleteSelectedNotes\(\) \{\s*if \(!clip \|\| !activeSelectedNoteIds\.length\) return false\s*if \(isTrackFrozen\)/)
  assert.match(gm, /function controllerPasteProblem[\s\S]{0,320}if \(isTrackFrozen\) return frozenMessage\(\)/)
  assert.match(gm, /function deleteSelectedControlPoints\(\) \{\s*if \(!clip \|\| !selectedControlIds\.length\) return false\s*if \(isTrackFrozen\)/)

  // W19-D2-03: AutomationLane locks Global expression knob on non-live frozen lanes
  assert.match(auto, /const laneLockedByFreeze = Boolean\(props\.track\?\.frozen && \(tab === 'breath' \|\| \(lane !== 'volume' && lane !== 'pan'\)\)\)/)
  assert.match(auto, /function applyGlobalOffset\(nextPct: number\) \{\s*if \(laneLockedByFreeze\) \{\s*setGlobalOffsetPct\(0\)\s*prevGlobalPctRef\.current = 0\s*return\s*\}/)
  assert.match(auto, /disabled=\{laneLockedByFreeze\}/)
})

test('ArrangementView, TrackList, TransportBar, and MixerPanel enforce frozen guards, safe pointercancel, and BPM draft preservation (W19-D3-01..05)', () => {
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  const tracks = readFileSync(join(frontendDir, 'src/components/TrackList.tsx'), 'utf-8')
  const transport = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  const mixer = readFileSync(join(frontendDir, 'src/components/MixerPanel.tsx'), 'utf-8')

  // W19-D3-01: deleteClip filters editable items in mixed selections while preserving all-frozen global error path
  assert.match(arr, /function deleteClip[\s\S]{0,420}const editable = items\.filter\(item => !trackById\(item\.trackId\)\?\.frozen\)\s*if \(!editable\.length\)/)
  assert.match(arr, /const skippedFrozen = items\.find\(item => trackById\(item\.trackId\)\?\.frozen\)/)

  // W19-D3-02: ArrangementView <canvas> uses dedicated onPointerCancel that restores transient state without calling server APIs
  assert.match(arr, /function onPointerCancel\(event: React\.PointerEvent\)/)
  assert.match(arr, /onPointerUp=\{onPointerUp\} onPointerCancel=\{onPointerCancel\}/)
  assert.doesNotMatch(arr, /onPointerCancel=\{onPointerUp\}/)

  // W19-D3-03: TrackList blocks voice drops on frozen vocal tracks before markVoiceUsed
  assert.match(tracks, /function replaceTrackVoice[\s\S]{0,300}if \(track\.frozen\) \{/)
  assert.match(tracks, /onDragOver=\{event => \{ if \(track\.type === 'vocal' && !track\.frozen && event\.dataTransfer\.types\.includes\('application\/x-bdf-studio-voice'\)\)/)

  // W19-D3-04: TransportBar clears bpmDraft only when pointer drag crosses threshold in onTempoPointerMove
  assert.doesNotMatch(transport, /function onTempoPointerDown\([^)]*\) \{\s*if \(event\.button !== 0\) return\s*setBpmDraft\(null\)/)
  assert.match(transport, /if \(!drag\.moved && Math\.abs\(deltaY\) < 3\) return\s*if \(!drag\.moved\) \{\s*setBpmDraft\(null\)\s*bpmEditBaselineRef\.current = null\s*\}/)

  // W19-D3-05: MixerPanel RoomEffectPanel locks markers for frozen vocal tracks
  assert.match(mixer, /const updateFromPointer = \(trackId: string, clientX: number, clientY: number\) => \{\s*const targetTrack = vocalTracks\.find\(item => item\.id === trackId\)\s*if \(!targetTrack \|\| targetTrack\.frozen\) return/)
  assert.match(mixer, /const locked = Boolean\(track\.frozen\)/)
  assert.match(mixer, /onKeyDown=\{event => \{\s*if \(locked\) return/)
})

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'

const frontendDir = new URL('..', import.meta.url).pathname

test('App.tsx clears guideTimer on fadeOutPlaybackGraph, latches playbackStartMs post-await, and i18n syncs storage events across windows (W20-D1-01, W20-D1-02, W20-D4-01)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  const i18n = readFileSync(join(frontendDir, 'src/i18n/index.tsx'), 'utf-8')

  // W20-D1-01: fadeOutPlaybackGraph clears active guideTimer immediately so async rebuilds cannot orphan oscillators
  assert.match(app, /const fadeOutPlaybackGraph = useCallback\(\([^)]*\) => \{\s*discardPendingLoopGraph\(\)\s*if \(playback\.current\.guideTimer !== undefined\) \{\s*window\.clearInterval\(playback\.current\.guideTimer\)\s*playback\.current\.guideTimer = undefined\s*\}/)

  // W20-D1-02: playbackStartMs is latched once post-await alongside playback.current.startMs = startedAtMs, not pre-await
  assert.match(app, /playback\.current\.timingProject = targetProject\s*\}/)
  assert.match(app, /const startedAtMs = performance\.now\(\)\s*playback\.current\.pendingSeekTicks = null\s*playback\.current\.startMs = startedAtMs[\s\S]{0,260}if \(midiSessionRef\.current && !midiSessionRef\.current\.playbackWasRunning && midiSessionRef\.current\.playbackStartMs === null\) \{\s*midiSessionRef\.current\.playbackStartMs = startedAtMs\s*\}/)
  const latches = [...app.matchAll(/midiSessionRef\.current\.playbackStartMs = startedAtMs/g)]
  assert.equal(latches.length, 1, 'midiSessionRef.current.playbackStartMs should only latch after async preparation succeeds')

  // W20-D4-01: I18nProvider listens to window storage events for UI_LOCALE_STORAGE_KEY
  assert.match(i18n, /const onStorage = \(event: StorageEvent\) => \{\s*if \(event\.key !== UI_LOCALE_STORAGE_KEY\) return\s*const next = normalizeLocaleToken\(event\.newValue\)\s*if \(!next\) return\s*syncActiveLocale\(next\)\s*setLocaleState\(current => \(current === next \? current : next\)\)\s*\}\s*window\.addEventListener\('storage', onStorage\)/)
})

test('PianoRoll, AutomationLane, and GeneralMidiEditor guard remaining frozen-track edit paths cleanly (W20-D2-01..03)', () => {
  const piano = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  const auto = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')
  const gm = readFileSync(join(frontendDir, 'src/components/GeneralMidiEditor.tsx'), 'utf-8')

  // W20-D2-01: PianoRoll frozen guards across vibrato, pitch anchors, pointer tools, inline lyric, duplicate, language, fill lyrics, quantize, nudge
  for (const fnPattern of [
    /function deleteSelectedVibratos\(\) \{\s*if \(!selectedVibratoNoteIds\.length\) return\s*if \(isTrackFrozen\)/,
    /function deleteSelectedPitchAnchors\(\) \{\s*if \(!selectedPitchAnchors\.length\) return\s*if \(isTrackFrozen\)/,
    /function onDoubleClick\(event: React\.MouseEvent\) \{[\s\S]{0,180}if \(isTrackFrozen\) \{\s*if \(hit\) notifyFrozenTrack\(\)\s*return\s*\}/,
    /function commitLyric\([^)]*\) \{\s*if \(!editing\) return\s*if \(isTrackFrozen\) \{\s*setEditing\(null\)\s*notifyFrozenTrack\(\)\s*return\s*\}/,
    /function duplicateSelection\(\) \{\s*const notes = selectedNotes\(\)\s*if \(!notes\.length\) return\s*if \(isTrackFrozen\)/,
    /function setSelectedNoteLanguage\([^)]*\) \{\s*if \(!props\.track \|\| !selectedNoteIds\.length\) return\s*if \(isTrackFrozen\)/,
    /function fillBlankLyrics\(\) \{\s*if \(!props\.track \|\| props\.track\.type !== 'vocal' \|\| !blankLyricCount\) return\s*if \(isTrackFrozen\)/,
    /function quantizeSelection\(\) \{\s*if \(!props\.track\) return\s*if \(isTrackFrozen\)/,
    /function openVibratoEditor\([^)]*\) \{\s*if \(selectedNoteIds\.length !== 1\) return\s*if \(isTrackFrozen\)/,
    /function updateVibrato\([^)]*\) \{\s*if \(isTrackFrozen\)/,
    /function nudgeSelection\([^)]*\) \{\s*if \(!props\.track \|\| !selectedNoteIds\.length\) return\s*if \(isTrackFrozen\)/,
  ]) {
    assert.match(piano, fnPattern)
  }
  assert.match(piano, /disabled=\{!selectedNoteIds\.length \|\| isTrackFrozen\}/)
  assert.match(piano, /className="tool v2-ghost-text-btn"\s*disabled=\{isTrackFrozen\}/)

  // W20-D2-02: AutomationLane locks canvas interactions, paste, delete, and breath controls when laneLockedByFreeze is true
  assert.match(auto, /if \(laneLockedByFreeze\) \{\s*if \(tab === 'breath' && event\.button === 0\) \{[\s\S]{0,200}\}\s*setAutomationClipboardError\(frozenLaneMessage\(\)\)\s*return\s*\}\s*if \(canvasPointerTxRef\.current[\s\S]{0,200}return\s*(?:canvasPointerTxRef\.current = true\s*)?props\.beginTransaction\(\)/)
  assert.match(auto, /function automationPasteProblem[\s\S]{0,160}if \(laneLockedByFreeze\) return frozenLaneMessage\(\)/)
  assert.match(auto, /function deleteAutomationSelection\(\) \{\s*if \(!props\.track \|\| !selection\) return\s*if \(laneLockedByFreeze\)/)
  assert.match(auto, /function updateSelectedBreath\([^\n]*\) \{\s*if \(!props\.track \|\| !selectedBreath\) return\s*if \(laneLockedByFreeze\)/)
  assert.match(auto, /function addAllBreaths\(\) \{\s*if \(!props\.track\) return\s*if \(laneLockedByFreeze\)/)
  assert.match(auto, /<button className="tiny-button" disabled=\{laneLockedByFreeze\} onClick=\{addAllBreaths\}/)

  // W20-D2-03: GeneralMidiEditor locks keyboard nudge/resize, articulation, clip split/dup/name/disable/delete when frozen
  for (const fnPattern of [
    /function setSelectedArticulation\([^)]*\) \{\s*if \(!clip \|\| !activeSelectedNoteIds\.length\) return\s*if \(isTrackFrozen\)/,
    /function moveSelectedNotesBy\([^)]*\) \{\s*const selected = selectedNotes\(\)\s*if \(!clip \|\| !selected\.length\) return false\s*if \(isTrackFrozen\)/,
    /function resizeSelectedNotesBy\([^)]*\) \{\s*const selected = selectedNotes\(\)\s*if \(!clip \|\| !selected\.length\) return false\s*if \(isTrackFrozen\)/,
    /function duplicateClip\(\) \{\s*if \(!clip\) return\s*if \(isTrackFrozen\)/,
    /function splitClipAtPlayhead\(\) \{\s*if \(!clip\) return\s*if \(isTrackFrozen\)/,
  ]) {
    assert.match(gm, fnPattern)
  }
  assert.match(gm, /disabled=\{!activeSelectedNoteIds\.length \|\| isTrackFrozen\}/)
  assert.match(gm, /className="v2-gm-clip-name" disabled=\{isTrackFrozen\}/)
})

test('ArrangementView rippleDeleteAcrossTracks and TrackList OpenUtau host inputs respect frozen tracks (W20-D3-01, W20-D3-02)', () => {
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  const tracks = readFileSync(join(frontendDir, 'src/components/TrackList.tsx'), 'utf-8')

  // W20-D3-01: rippleDeleteAcrossTracks surfaces frozen error & closes menu when all frozen, preserves frozen selection on mixed deletes
  assert.match(arr, /function rippleDeleteAcrossTracks[\s\S]{0,600}if \(!items\.length\) \{\s*const owner = trackById\(allItems\[0\]\.trackId\)\s*if \(owner\) setClipToolError\(frozenTrackMessage\(owner\)\)\s*setMenu\(null\)\s*return\s*\}/)
  assert.match(arr, /function rippleDeleteAcrossTracks[\s\S]{0,20000}setSelectedClips\(current => current\.filter\(sel => !items\.some\(item => item\.trackId === sel\.trackId && item\.clipId === sel\.clipId\)\)\)/)

  // W20-D3-02: TrackList OpenUtau host inputs disabled and guarded when menuTrack.frozen
  assert.match(tracks, /aria-label=\{t\('OpenUtau singer id'\)\}[\s\S]{0,160}disabled=\{Boolean\(menuTrack\.frozen\)\}/)
  assert.match(tracks, /aria-label=\{t\('OpenUtau phonemizer id'\)\}[\s\S]{0,160}disabled=\{Boolean\(menuTrack\.frozen\)\}/)
})

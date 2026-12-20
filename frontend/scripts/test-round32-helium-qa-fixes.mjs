import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W32-D1: App failed rebuild/resume stops transport+RAF, video offset_ticks origin-relative, videoVisualAlphaAt fade-out, deleteProjectById live deletingActive', () => {
  const app = read('App.tsx')
  assert.match(app, /if \(!ok && playback\.current\.generation === rebuildGen && !playback\.current\.starting\) \{\s*\n\s*stopPlaybackAudio\(\)\s*\n\s*setPlaying\(false\)\s*\n\s*cancelAnimationFrame\(playback\.current\.raf\)/)
  assert.match(app, /if \(!ok && playback\.current\.generation === resumeGen && !playback\.current\.starting\) \{\s*\n\s*stopPlaybackAudio\(\)\s*\n\s*setPlaying\(false\)\s*\n\s*cancelAnimationFrame\(playback\.current\.raf\)/)
  assert.match(app, /const sourceOffsetSeconds = secondsBetweenTicks\(targetProject, item\.sourceStartTicks - item\.sourceOffsetTicks, item\.sourceStartTicks\) \+ prerollClipped/)
  assert.match(app, /if \(!\(await dawConfirm\(tr\('Delete project “\{title\}”\? This cannot be undone\.', \{ title: targetTitle \}\), \{ danger: true \}\)\)\) return\s*\n\s*const deletingActive = targetId === projectRef\.current\?\.id/)

  const video = read('video.ts')
  assert.match(video, /const visibleDuration = Math\.min\(timing\.durationSeconds, sourceRemaining\)/)
  assert.match(video, /const beforeEnd = visibleDuration - local/)
  assert.match(video, /const beforeEnd = timing\.durationSeconds - local/)
})

test('W32-D2: TempoLane blurs before beginTransaction/hits, GeneralMidiEditor IME & right-button guards, SignatureLane commitEditing boolean, ChordLane hover guard', () => {
  const tempo = read('components/TempoLane.tsx')
  const blurIdx = tempo.indexOf('activeEl.blur()')
  const hitIdx = tempo.indexOf('const hit = pointHit(pos.x, pos.y)')
  const beginIdx = tempo.indexOf('props.beginTransaction()', hitIdx)
  assert.ok(blurIdx > 0 && hitIdx > blurIdx && beginIdx > hitIdx, 'TempoLane must blur active input before hit testing and beginTransaction')

  const gm = read('components/GeneralMidiEditor.tsx')
  assert.match(gm, /if \(event\.button === 2 && lane\.key !== 'velocity'\) \{\s*\n\s*if \(dragRef\.current \|\| controlDragRef\.current \|\| controlMarqueeRef\.current \|\| noteMarqueeRef\.current\) return/)
  assert.match(gm, /if \(controlDragRef\.current\?\.mode === 'erase'\) \{/)
  assert.match(gm, /if \(!isImeComposing\(event\) && event\.key === 'Enter'\) event\.currentTarget\.blur\(\)/)

  const sig = read('components/SignatureLane.tsx')
  assert.match(sig, /function commitEditing\(state = editing\): boolean/)
  assert.match(sig, /if \(editing && !commitEditing\(\)\) return/)

  const chord = read('components/ChordLane.tsx')
  assert.match(chord, /const laneRef = useRef<HTMLDivElement \| null>\(null\)/)
  assert.match(chord, /if \(\(hoveringOtherPanel \|\| hoveringArrangementBody\) && !focusedInsideLane\) return/)
})

test('W32-D3: ArrangementView required expectedEpoch & guards & vocal clip split & sig collision, MixerPanel EffectsEditor epoch cleanup', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /function commitAsyncServerMutation\([\s\S]{0,180}expectedEpoch: number,/)
  const commitFn = arr.slice(arr.indexOf('function commitAsyncServerMutation('), arr.indexOf('function commitAsyncServerMutation(') + 260)
  assert.doesNotMatch(commitFn, /expectedEpoch\?: number/)
  assert.match(arr, /if \(prevBeforeExisting\.numerator === sig\.numerator && prevBeforeExisting\.denominator === sig\.denominator\) \{\s*\n\s*nextSigMap\.splice\(existingIdx, 1\)/)
  assert.match(arr, /if \(cStart < interval\.start && cEnd > interval\.end\)/)
  assert.match(arr, /splitClipIdMap\.set\(vocalClip\.id, right\.id\)/)
  assert.match(arr, /if \(!confirmed \|\| projectIdRef\.current !== targetProjectId \|\| projectEpochRef\.current !== epoch\) return/)

  const mixer = read('components/MixerPanel.tsx')
  assert.match(mixer, /useEffect\(\(\) => \{\s*\n\s*projectEpochRef\.current \+= 1\s*\n\s*setSaveChainDraft\(null\)\s*\n\s*return \(\) => \{\s*\n\s*projectEpochRef\.current \+= 1\s*\n\s*\}\s*\n\s*\}, \[props\.project\.id\]\)/)
})

test('W32-D4: HandoffPanel, RenderPanel, FlashScorePanel, SpeechStoryboard, MusicEnhancerPanel, SoundPool, SubWindowApp guards', () => {
  const handoff = read('components/HandoffPanel.tsx')
  assert.match(handoff, /data-testid="handoff-browse-button" disabled=\{!desktopNative \|\| Boolean\(busy\)\}/)
  assert.match(handoff, /data-testid="handoff-scan-button" disabled=\{!handoffReady \|\| \(Boolean\(busy\) && busy !== 'settings' && busy !== 'directory'\)\}/)
  assert.match(handoff, /const parsed = JSON\.parse\(raw\.slice\(jsonStart\)\)/)

  const render = read('components/RenderPanel.tsx')
  assert.match(render, /async function convertCorrectedClipToMidi\(clipId: string\) \{[\s\S]{0,300}const seq = \+\+actionSeqRef\.current/)
  assert.match(render, /async function importDiffSingerPackage\(file: File\) \{[\s\S]{0,200}const seq = \+\+dsSeqRef\.current/)
  assert.match(render, /if \(!mountedRef\.current \|\| activeProjectIdRef\.current !== targetProjectId \|\| desktopExportSeqRef\.current !== seq\) return/)

  const flash = read('components/FlashScorePanel.tsx')
  assert.match(flash, /const activePollTokenRef = useRef\(0\)/)
  assert.match(flash, /if \(activePollTokenRef\.current === pollToken\) \{/)
  assert.match(flash, /const abcDownloadSeqRef = useRef\(0\)/)

  const speech = read('components/SpeechStoryboard.tsx')
  assert.match(speech, /const projectEpochRef = useRef\(0\)/)
  assert.match(speech, /const parseSeqRef = useRef\(0\)/)
  assert.match(speech, /putSeqRef\.current \+= 1\s*\n\s*parseSeqRef\.current \+= 1/)

  const enhancer = read('components/MusicEnhancerPanel.tsx')
  assert.match(enhancer, /const genSeqRef = useRef\(0\)/)
  assert.match(enhancer, /const commitSeqRef = useRef\(0\)/)
  assert.match(enhancer, /const cancelSeqRef = useRef\(0\)/)

  const pool = read('components/SoundPool.tsx')
  assert.match(pool, /const actionSeqRef = useRef\(0\)/)
  assert.match(pool, /actionSeqRef\.current === seq/)

  const sub = read('components/SubWindowApp.tsx')
  assert.equal((sub.match(/loudnessResetPendingRef\.current = false/g) || []).length >= 4, true)
  assert.match(sub, /const projectSwitchSeqRef = useRef\(0\)/)
})

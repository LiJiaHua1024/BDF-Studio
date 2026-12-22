import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('AutomationLane cleans up breath intensity transactions via window release/blur/unmount and ignores left gutter clicks (H1-1, H1-3)', () => {
  const lane = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')
  assert.match(lane, /if \(pos\.x < KEY_WIDTH\) return/)
  assert.match(lane, /const finishBreathPointerTx = useCallback\(\(\) => \{[\s\S]{0,260}endTransactionRef\.current\(\)/)
  assert.match(lane, /const startBreathPointerTx = useCallback\(\(event: React\.PointerEvent\) => \{[\s\S]{0,480}window\.addEventListener\('pointerup', onRelease\)[\s\S]{0,100}window\.addEventListener\('pointercancel', onRelease\)[\s\S]{0,100}window\.addEventListener\('blur', onRelease\)/)
  assert.match(lane, /useEffect\(\(\) => \(\) => finishBreathPointerTx\(\), \[finishBreathPointerTx\]\)/)
  assert.match(lane, /onPointerDown=\{startBreathPointerTx\}/)
})

test('PianoRoll off-grid resize allows shrinking notes down to 1 tick instead of full grid step (H1-2)', () => {
  const pr = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  assert.match(pr, /const offGrid = event\.ctrlKey \|\| event\.metaKey \|\| snapStep === null/)
  const resizeMatches = [...pr.matchAll(/const minDur = \(id: string\) => \(offGrid \? 1 : Math\.min\(step, originals\[id\]\.duration\)\)/g)]
  assert.equal(resizeMatches.length, 2, 'Both resize and resize-start should honor offGrid 1-tick floor')
})

test('ArrangementView restores original fades on stretch-right pointerUp and clips playhead/vocal progress to LABEL_WIDTH (H2-1, H2-2)', () => {
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  assert.match(arr, /originalFadeIn\?: number\s*originalFadeOut\?: number/)
  assert.match(arr, /originalFadeIn: edgeHit\.clip\.fade_in_ticks \|\| 0,\s*originalFadeOut: edgeHit\.clip\.fade_out_ticks \|\| 0,/)
  assert.match(arr, /if \(drag\.originalFadeIn !== undefined\) restoreClip\.fade_in_ticks = drag\.originalFadeIn\s*if \(drag\.originalFadeOut !== undefined\) restoreClip\.fade_out_ticks = drag\.originalFadeOut/)

  assert.match(arr, /if \(px < LABEL_WIDTH\) \{\s*el\.style\.display = 'none'\s*\} else \{\s*el\.style\.display = ''/)
  assert.match(arr, /const x = Math\.max\(LABEL_WIDTH, rawX\)\s*const w = Math\.max\(0, rawX \+ rawW - x\)/)
  assert.match(arr, /style=\{\{ display: playheadOverlayX < LABEL_WIDTH \? 'none' : undefined, transform: `translateX\(\$\{playheadOverlayX\}px\)` \}\}/)
})

test('VideoLane and TempoLane preserve draft text during gain and BPM editing so clear/negative typing works (H2-3, H2-4)', () => {
  const video = readFileSync(join(frontendDir, 'src/components/VideoLane.tsx'), 'utf-8')
  assert.match(video, /const \[gainDraft, setGainDraft\] = useState/)
  assert.match(video, /const gainFocusedRef = useRef\(false\)/)
  assert.match(video, /if \(!trimmed \|\| trimmed === '-' \|\| trimmed === '\.' \|\| trimmed === '-\.' \|\| trimmed\.endsWith\('\.'\)\) return/)

  const tempo = readFileSync(join(frontendDir, 'src/components/TempoLane.tsx'), 'utf-8')
  assert.match(tempo, /const \[selectedBpmDraft, setSelectedBpmDraft\] = useState\(''\)/)
  assert.match(tempo, /const \[menuBpmDraft, setMenuBpmDraft\] = useState\(''\)/)
  assert.match(tempo, /value=\{menuBpmDraft\}/)
  assert.match(tempo, /value=\{selectedBpmDraft\}/)
})

test('App and SubWindowApp fix concurrent save races, guard project transitions on save flush, isolate MIDI loop-wrap startMs, and defer playback.current.ctx (H3-1..H3-5)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.match(app, /const preMergeLocal = clone\(active\)/)
  assert.match(app, /const postMerge = mergeCrossWindowProjects\(preMergeLocal, activeAfterSave, toSave\)/)
  assert.match(app, /const ensureSavedBeforeProjectTransition = useCallback\(async \(transitionSeq: number\): Promise<boolean> => \{/)
  assert.equal((app.match(/ensureSavedBeforeProjectTransition\(transitionSeq\)/g) || []).length, 6, 'All 6 transition paths should check ensureSavedBeforeProjectTransition')
  assert.match(app, /playbackStartMs: number \| null/)
  assert.match(app, /const playbackZero = !session\.playbackWasRunning && session\.playbackStartMs !== null\s*\? session\.playbackStartMs\s*: session\.startMs/)
  assert.match(app, /midiSessionRef\.current\.playbackStartMs = startedAtMs/)
  const ctxAfterBus = app.match(/orderedBuses = busTopology\(targetProject\)[\s\S]{0,260}playback\.current\.ctx = ctx/)
  assert.ok(ctxAfterBus, 'playback.current.ctx should only be assigned after busTopology and staleness checks pass')

  const sub = readFileSync(join(frontendDir, 'src/components/SubWindowApp.tsx'), 'utf-8')
  assert.match(sub, /const preMergeLocal = clone\(latest\)/)
  assert.match(sub, /const mergeBase = remoteMerged \? preMergeLocal : payloadToSave\s*const mergedAfter = mergeCrossWindowProjects\(mergeBase, current, saved\)/)
  assert.match(sub, /if \(message\.type === 'project_switch'\)[\s\S]{0,480}flushPendingSaveRef\.current\(\)/)

  const zhShell = readFileSync(join(frontendDir, 'src/i18n/zhCN/shell.ts'), 'utf-8')
  assert.ok(zhShell.includes("'Please save or resolve conflicts on the current project before switching projects.':"))
})

test('RenderPanel uses isAudioTargetTrack for placement/import/SoundPool and resets stuck videoRangeMode loop state (H4-1, H4-2)', () => {
  const rp = readFileSync(join(frontendDir, 'src/components/RenderPanel.tsx'), 'utf-8')
  assert.match(rp, /function isAudioTargetTrack\(track\?: Track\): boolean \{\s*return track\?\.type === 'audio' \|\| track\?\.type === 'accompaniment'\s*\}/)
  assert.equal((rp.match(/isAudioTargetTrack\(props\.track\)/g) || []).length, 3, 'placeMedia, importClipFile, and SoundPool should all use isAudioTargetTrack')
  assert.match(rp, /if \(videoRangeMode === 'loop' && !playbackLoop\) setVideoRangeMode\('video'\)/)
})

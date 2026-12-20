import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W28-D1-01..05: eventStream lifecycle, App saveProjectNow merge guard, oscillator fade gains, short-loop rebuild, remote delete reset', () => {
  const stream = read('eventStream.ts')
  assert.doesNotMatch(stream, /beforeunload/)
  assert.match(stream, /window\.addEventListener\('pagehide', onPageHide\)/)
  assert.match(stream, /window\.addEventListener\('pageshow', onPageShow\)/)
  assert.match(stream, /sharedSource\.readyState !== EventSource\.CLOSED/)
  assert.match(stream, /sharedSource\.readyState === EventSource\.CLOSED/)

  const app = read('App.tsx')
  assert.match(app, /let needsPostSaveMerge = false/)
  assert.match(app, /setProjectRef\(clone\(merged\)\)\s*\n\s*applyLoopFromProject\(merged\)\s*\n\s*needsPostSaveMerge = false/)
  assert.match(app, /if \(needsPostSaveMerge && localDirtySeqRef\.current !== seqAtExec\)/)
  assert.match(app, /const fadedGains = new Set<GainNode>\(\)/)
  assert.match(app, /const ensureMidiTransitionGain = \(\) =>/)
  assert.match(app, /const guideTransitionGain = ctx\.createGain\(\)/)
  assert.match(app, /boundaryDeferWindow = Math\.min\(0\.55, loopSeconds \* 0\.4\)/)
  assert.match(app, /rebuildDeferCount < 6 && timeUntilBoundary > 0 && timeUntilBoundary < boundaryDeferWindow/)
  assert.match(app, /setSelectedTrackId\(next\.tracks\[0\]\?\.id\)\s*\n\s*setSourceAudio\(''\)\s*\n\s*setSourceClipId\(undefined\)/)
})

test('W28-D2-01..08: PianoRoll, AutomationLane, GeneralMidiEditor, TempoLane, ChordLane fixes', () => {
  const piano = read('components/PianoRoll.tsx')
  assert.match(piano, /const jaPunctuation = new Set\(Array\.from\("・「」『』〜~'"\)\)/)
  assert.match(piano, /!\/\\s\/u\.test\(char\)/)
  assert.match(piano, /const hitNote = useCallback\(\(x: number, y: number\) => \{\s*if \(!props\.track \|\| x < KEY_WIDTH \|\| y < RULER_HEIGHT \|\| y >= laneTop\(\)\) return null/)
  assert.match(piano, /if \(props\.track\.frozen\) \{\s*melismaGestureRef\.current = null\s*setMelismaDraft\(null\)\s*props\.endTransaction\(\)/)

  const auto = read('components/AutomationLane.tsx')
  assert.match(auto, /setSelection\(null\)\s*\n\s*setSelectedBreathId\(null\)\s*\n\s*setAutomationClipboardError\(''\)/)
  assert.match(auto, /const seedEnd = clip && lane !== 'volume' && lane !== 'pan'\s*\?\s*endTick\s*:\s*Math\.max\(startTick \+ ppq, endTick\)/)

  const gm = read('components/GeneralMidiEditor.tsx')
  assert.match(gm, /setClipboardError\(''\)\s*\n\s*setContextMenu\(null\)\s*\n\s*setActionsMenuOpen\(false\)/)

  const tempo = read('components/TempoLane.tsx')
  assert.match(tempo, /function onDoubleClick\(event: React\.MouseEvent\) \{\s*const pos = pointer\(event\)\s*if \(pos\.x < LABEL_WIDTH\) return/)

  const chord = read('components/ChordLane.tsx')
  assert.match(chord, /const lastEnd = Math\.max\(1, \.\.\.clip\.chords\.map\(chord => chord\.start_ticks \+ chord\.duration_ticks\)\)/)
})

test('W28-D3-01..06: ArrangementView chord loop_count=0-based ripple, async guards, TrackList & Mixer resets, ruler label clamping', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /const loops = Math\.max\(0, cc\.loop_count \|\| 0\) \+ 1/)
  assert.match(arr, /if \(!nextChords\.length\) return \[\]/)
  assert.match(arr, /loop_count: 0, chords: nextChords/)
  assert.match(arr, /async function runVocalRangeMutation\([^)]*targetProjectId = props\.project\.id\)/)
  assert.match(arr, /async function copyVocalSelection\([^)]*targetProjectId = props\.project\.id\)/)
  assert.match(arr, /setClipProcessing\(''\)\s*\n\s*setWarpDragPreview\(null\)\s*\n\s*setSnapGuideTicks\(null\)/)
  assert.match(arr, /const loopLabelMaxW = ex - loopLabelStart - 4/)
  assert.match(arr, /const repaintLabelMaxW = ex - repaintLabelStart - 4/)

  const tracks = read('components/TrackList.tsx')
  assert.match(tracks, /setDoublesTrackId\(null\)\s*\n\s*setDoublesBusy\(false\)\s*\n\s*setHarmonyTrackId\(null\)\s*\n\s*setHarmonyBusy\(false\)/)

  const mixer = read('components/MixerPanel.tsx')
  assert.match(mixer, /setSaveChainDraft\(null\)/)
  assert.match(mixer, /setFxTarget\(null\)\s*\n\s*setRoutingTarget\(null\)\s*\n\s*setConfirmDeleteBusId\(null\)/)
  assert.match(mixer, /const \[cycleNotice, setCycleNotice\] = useState\(false\)\s*\n\s*useEffect\(\(\) => \{\s*setCycleNotice\(false\)\s*\}, \[props\.ownerKind, props\.ownerId\]\)/)
})

test('W28-D4-01..05: DraftNumberInput dirtyRef, MusicEnhancer abRequestRef, TransportBar IME guard, SubWindow catch, Handoff/Render resets', () => {
  const dni = read('components/daw/DraftNumberInput.tsx')
  assert.match(dni, /const dirtyRef = useRef\(false\)/)
  assert.match(dni, /if \(!dirtyRef\.current\) \{\s*setDraft\(null\)\s*return\s*\}/)

  const enh = read('components/MusicEnhancerPanel.tsx')
  assert.match(enh, /const activeJobId = abJobRef\.current \|\| abRequestRef\.current/)

  const tb = read('components/TransportBar.tsx')
  assert.match(tb, /onKeyDown=\{event => \{\s*if \(isImeComposing\(event\)\) return\s*if \(event\.key === 'Escape'\)/)

  const sub = read('components/SubWindowApp.tsx')
  assert.match(sub, /await loadProjectById\(targetProjectId, \{ preferExplicit: true \}\)\s*\n\s*\} catch \(err: any\) \{\s*if \(projectSwitchSeqRef\.current === switchSeq\) setError\(err\?\.message \|\| String\(err\)\)/)

  assert.match(read('components/HandoffPanel.tsx'), /setArtifact\(null\)\s*\n\s*\}, \[props\.project\.id\]\)/)
  assert.match(read('components/RenderPanel.tsx'), /setDesktopExportResult\(null\)\s*\n\s*\}, \[props\.project\.id\]\)/)
})

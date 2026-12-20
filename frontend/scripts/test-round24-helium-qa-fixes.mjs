import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W24-D1: App.tsx input monitor limiter safety, rebuild failure handling, undo guards, loop boundary, project_deleted epoch', () => {
  const app = read('App.tsx')
  assert.match(app, /const inputMonitorEffectSeqRef = useRef<Map<string, number>>\(new Map\(\)\)/)
  assert.match(app, /inputMonitorEffectSeqRef\.current\.delete\(trackId\)/)
  assert.match(app, /const needsLimiterWorklet = \(latestTrack\.effects \|\| \[\]\)\.some\(/)
  assert.match(app, /if \(needsLimiterWorklet\) \{\s*void ensureLimiterWorklet\(ctx\)\.then\(/)
  assert.match(app, /const rebuildPromise = schedulePlayback\(current, ticks, Boolean\(ctx\) && !tempoChanged, 0\.09\)/)
  assert.match(app, /const resumePromise = schedulePlayback\(current, resumeTicks, true, 0\.03\)/)
  assert.equal([...app.matchAll(/if \(crossWindowConflictRef\.current\?\.projectId === current\.id\) return\s*clearTransactionState\(\)/g)].length, 2)
  assert.match(app, /const committed = commitPendingLoopGraph\(\)\s*if \(committed\) \{/)
  assert.match(app, /if \(projectRef\.current\?\.id === deletedId && locallyDeletingProjectId\.current !== deletedId\) \{[\s\S]{0,600}projectTransitionSeqRef\.current[\s\S]{0,600}activeProjectEpochRef\.current[\s\S]{0,600}catch \(err: any\)/)
})

test('W24-D2: AutomationLane global clamp sync & canvas drag cancel; PianoRoll stroke reversal, voicing abs_pitch & state resets', () => {
  const auto = read('components/AutomationLane.tsx')
  assert.match(auto, /const appliedDelta = nextValue - point\.value/)
  assert.match(auto, /const nextAbs = Math\.max\(0, Math\.min\(127, point\.absolute_pitch \+ appliedDelta \/ 100\)\)/)
  assert.match(auto, /const cancelActiveCanvasDrag = useCallback\(/)
  assert.match(auto, /useEffect\(\(\) => \(\) => cancelActiveCanvasDrag\(\), \[cancelActiveCanvasDrag\]\)/)
  assert.equal([...auto.matchAll(/canvasPointerTxRef\.current = true/g)].length, 1)

  const pr = read('components/PianoRoll.tsx')
  assert.match(pr, /stroke\.points = stroke\.points\.filter\(existing => existing === last \|\| existing\.ticks < lo \|\| existing\.ticks > hi\)/)
  assert.match(pr, /\.\.\.\(rightmost\.absolute_pitch != null \? \{ absolute_pitch: rightmost\.absolute_pitch \} : \{\}\)/)
  assert.match(pr, /setVibratoEditor\(null\)\s*setBatchLyricEditor\(null\)\s*setPhonemeEditor\(null\)\s*setEditing\(null\)/)
  assert.match(pr, /\[editing, props\.track, editorNotes\]/)
})

test('W24-D3: ArrangementView frozen deleteClip, FX badge reserve, rippleDelete selection; MixerPanel bypassed badges; Video/Signature/TrackList/ChordLane', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /function deleteClip[\s\S]{0,400}if \(!editable\.length\) \{\s*const owner = trackById\(items\[0\]\.trackId\)\s*if \(owner\) setClipToolError\(frozenTrackMessage\(owner\)\)\s*setMenu\(null\)\s*return\s*\}/)
  assert.match(arr, /const rightReserve = bpmReserve \+ fxReserve/)
  assert.match(arr, /function rippleDeleteClip[\s\S]{0,2500}setSelectedClips\(current => current\.filter\(sel => !editable\.some\(item => item\.trackId === sel\.trackId && item\.clipId === sel\.clipId\)\)\)/)

  const mixer = read('components/MixerPanel.tsx')
  assert.match(mixer, /eqEffect\?\.active && !eqEffect\.bypassed \? 'active' : ''/)
  assert.match(mixer, /verbEffect\?\.active && !verbEffect\.bypassed \? 'active' : ''/)

  const video = read('components/VideoLane.tsx')
  assert.match(video, /function onPointerDown[\s\S]{0,200}if \(x < LABEL_WIDTH\) return/)
  assert.match(video, /const labelX = Math\.max\(LABEL_WIDTH \+ 8, x \+ 8\)/)
  assert.match(video, /if \(!clip\) \{\s*ctx\.fillStyle = '#9da3b0'/)
  assert.match(video, /title=\{t\('Video volume'\)\}[\s\S]{0,120}defaultValue=\{0\.8\}/)

  const sig = read('components/SignatureLane.tsx')
  assert.match(sig, /function onDoubleClick[\s\S]{0,200}if \(pos\.x < LABEL_WIDTH\) return/)

  const trackList = read('components/TrackList.tsx')
  assert.match(trackList, /ariaLabel=\{t\('Track volume'\)\} min=\{0\} max=\{2\}/)

  const chord = read('components/ChordLane.tsx')
  assert.match(chord, /title=\{t\('Chord volume'\)\}[\s\S]{0,120}defaultValue=\{0\.8\}/)
})

test('W24-D4: Popover z-index/positioning CSS, SubWindow diagnostic guard, FlashScore/Handoff zh-CN i18n', () => {
  const styles = read('styles.css')
  assert.match(styles, /\.tempo-range-popover \{[\s\S]{0,120}top: calc\(100% \+ 4px\);\s*bottom: auto;\s*z-index: 40;/)
  assert.match(styles, /\.video-lane:has\(\.video-picture-mini\[data-open="true"\]\),\s*\.video-lane-controls:has\(\.video-picture-mini\[data-open="true"\]\) \{ z-index: 40; \}/)

  const lanesCss = read('styles/tracks-mixer-lanes.css')
  assert.match(lanesCss, /\.tempo-lane:has\(\.tempo-range-popover\) \{\s*z-index: 40;\s*\}/)

  const sub = read('components/SubWindowApp.tsx')
  assert.match(sub, /const diagnosticUrl = diagnosticPath \? renderFileUrl\(diagnosticPath\) : null\s*if \(!diagnosticUrl\) return null/)

  const flash = read('components/FlashScorePanel.tsx')
  assert.match(flash, /t\('L:1\/16 · Score Notation'\)/)
  assert.match(flash, /tStatus\(sessionStatus, locale\)/)

  const handoff = read('components/HandoffPanel.tsx')
  assert.match(handoff, /t\('native Reveal is unavailable in this browser\/host'\)/)
  assert.match(handoff, /<span>\{t\(event\.type\)\}<\/span>/)

  const zh = read('i18n/zhCN/studioInspector.ts')
  for (const key of [
    'L:1/16 · Score Notation',
    'native Reveal is unavailable in this browser/host',
    'mirrored_file',
    'external_audio',
    'handoff_error',
    'scan_warning',
  ]) {
    assert.ok(zh.includes(`'${key}':`), `missing zh-CN key: ${key}`)
  }
})

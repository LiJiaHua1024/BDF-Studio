import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = rel => readFileSync(join(frontendDir, rel), 'utf-8')

test('W23-D1: App.tsx auto-render, loudness context, snapshot, limiter eviction, and mixer_levels', () => {
  const app = read('src/App.tsx')
  assert.doesNotMatch(app, /if \(inFlightSaveRef\.current \|\| saveStateRef\.current === 'error'/)
  assert.match(app, /if \(!loudnessNode \|\| !loudnessSink \|\| loudnessNode\.context !== ctx\)/)
  assert.match(app, /vocal_render_mode: track\.vocal_render_mode \|\| null/)
  assert.match(app, /render_preroll_seconds: clip\.render_preroll_seconds \|\| 0/)
  assert.match(app, /promise\.catch\(\(\) => limiterWorkletLoads\.delete\(ctx\)\)/)
  assert.match(app, /const needsLimiterWorklet = \(track\.effects \|\| \[\]\)\.some\(/)
  assert.match(app, /if \(!playing && !hasOpenSubWindows && !anyInputMonitorActive\) return/)
  assert.match(app, /setSubWindowConnected\(true\)/)
})

test('W23-D2: AutomationLane pitch absolute_pitch, PianoRoll ja Kanji/phoneme clip/sibling, GM hitNote', () => {
  const auto = read('src/components/AutomationLane.tsx')
  assert.match(auto, /if \(merged\.absolute_pitch === undefined && prev\.absolute_pitch != null\)/)
  assert.match(auto, /const hasAbsAnchor = lane === 'pitch_cents' && pointDrag\.basePoint\.absolute_pitch != null/)
  assert.match(auto, /point\.absolute_pitch \+ appliedDelta \/ 100/)

  const pr = read('src/components/PianoRoll.tsx')
  assert.doesNotMatch(pr, /if \(\['ja', 'jp', 'japanese'\]\.includes\(mode\)\) return false/)
  assert.match(pr, /const targetsDiffSinger = props\.track\.vocal_engine !== 'soulx'/)
  assert.match(pr, /const clipLeft = Math\.max\(KEY_WIDTH, minPhX - 1\)/)
  assert.match(pr, /if \(tool === 'pencil' && !hit\) \{\s*const siblingHit = !event\.shiftKey \? hitSiblingNote\(x, y\) : null/)

  const gm = read('src/components/GeneralMidiEditor.tsx')
  assert.match(gm, /const handleW = Math\.min\(5, Math\.max\(2, Math\.floor\(w \/ 4\)\)\)/)
  assert.match(gm, /w > 6 && x >= x2 - handleW/)
})

test('W23-D3: ArrangementView sample drop, placeVoiceAt, resize undo, overlays, sticky labels & MixerPanel', () => {
  const arr = read('src/components/ArrangementView.tsx')
  assert.match(arr, /api\.insertSample\((?:props\.project\.id|targetProjectId), sampleId, \{ target_track_id: targetTrack!\.id, start_ticks: pos\.ticks \}\)/)
  assert.match(arr, /const existingViews = target \? vocalClipViews\(target, ppq\) : \[\]/)
  assert.match(arr, /props\.onProjectAdopted\?\.\(response\.project, undoBase\)/)
  assert.match(arr, /const overlayTop = Math\.max\(clipTop, bodyTopY\)/)
  assert.equal((arr.match(/const labelX = Math\.max\(LABEL_WIDTH \+ 6, x \+ 6\)/g) || []).length, 3)

  const mixer = read('src/components/MixerPanel.tsx')
  assert.match(mixer, /if \(vendor !== 'all' && chain\.vendor !== vendor\) return false/)
  assert.match(mixer, /eqOn \? \{ active: false \} : \{ active: true, bypassed: false \}/)
})

test('W23-D4: DawAudioPlayer, DawSlider, HandoffPanel, VideoMonitor, clipboard, CSS & zh-CN i18n', () => {
  const player = read('src/components/daw/DawAudioPlayer.tsx')
  assert.match(player, /const seekingPointerIdRef = useRef<number \| null>\(null\)/)
  assert.match(player, /\}, \[\]\)\s*\n\s*useEffect\(\(\) => \{\s*setPlaying\(false\)/)

  const slider = read('src/components/daw/DawSlider.tsx')
  assert.match(slider, /onKeyUp=\{event => \{/)
  const primCss = read('src/styles/primitives.css')
  assert.match(primCss, /\.bdf-slider-track-wrap \{[\s\S]*?overflow: visible;/)

  const handoff = read('src/components/HandoffPanel.tsx')
  assert.match(handoff, /copyTextToClipboard\(artifact\.primary_path\)/)

  const vm = read('src/components/VideoMonitor.tsx')
  assert.match(vm, /if \(!hasActiveTextSelection\(\)\) setComposerError\(''\)/)

  const clip = read('src/clipboard.ts')
  for (const sel of ['.add-layer-error', '.add-layer-warning', '.handoff-error', '.latency-calibration-error', '.inline-error', '.sound-pool-error']) {
    assert.ok(clip.includes(`'${sel}'`), `missing ${sel} in COPYABLE_UI_SELECTOR`)
  }

  const v2css = read('src/styles/v2-studio.css')
  assert.match(v2css, /\.flash-score-modal \.flash-status-head \{[\s\S]*?flex-wrap: wrap;/)
  assert.match(v2css, /\.bdf-modal \.shortcut-search input/)

  const zh = read('src/i18n/zhCN/studioInspector.ts')
  for (const key of ['Choose file', 'Choose audio file', 'Audio preview', 'Seek audio', 'Unmute', 'Reference voice preview', 'Render output preview', 'Enhancement progress', 'Candidate generation progress']) {
    assert.ok(zh.includes(`'${key}':`), `missing zh-CN translation for ${key}`)
  }

  assert.match(read('src/components/FlashScorePanel.tsx'), /tStatus\(status\.readiness \|\| 'Cold', locale\)/)
  assert.match(read('src/components/SystemDiagnosticsPanel.tsx'), /tStatus\(flashStatus\.readiness \|\| 'Cold', locale\)/)
})

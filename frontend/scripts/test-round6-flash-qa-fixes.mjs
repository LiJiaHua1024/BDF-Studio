import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('TransportBar startMidiRecording continues playback from pause anchor (H3-1)', () => {
  const bar = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  const midiBlock = bar.match(/onMidiRecordToggle\?\.\([\s\S]{0,220}propsRef\.current\.onPlayToggle\(([^)]*)\)/)
  assert.ok(midiBlock, 'startMidiRecording should call onPlayToggle')
  assert.equal(midiBlock[1], 'true')
})

test('PianoRoll Shift+ArrowLeft duration shrink never expands short notes, GeneralMidiEditor isolates layout dirty state (H1-1, H1-2)', () => {
  const pr = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  assert.match(pr, /const floor = delta < 0 \? Math\.min\(step, note\.duration_ticks\) : step/)
  assert.match(pr, /note\.duration_ticks = Math\.max\(floor, note\.duration_ticks \+ delta\)/)

  const gm = readFileSync(join(frontendDir, 'src/components/GeneralMidiEditor.tsx'), 'utf-8')
  assert.match(gm, /const layoutScopeKey = `\$\{props\.project\.id\}\|\$\{controllerLayoutMetadataKey\}`/)
  assert.match(gm, /const appliedLayoutScopeRef = useRef\(layoutScopeKey\)/)
  assert.match(gm, /if \(!controllerLayoutDirtyRef\.current \|\| appliedLayoutScopeRef\.current !== layoutScopeKey\) return/)
})

test('ArrangementView audio editor gain focus, pitch/formant sync, authed waveform cache eviction, clip teardown, and Mixer subwindow scroll (H2-1..H2-5)', () => {
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  const css = readFileSync(join(frontendDir, 'src/styles/v2-studio.css'), 'utf-8')

  assert.match(arr, /import \{ api, authedFetch, renderFileUrl \} from '\.\.\/api'/)
  assert.match(arr, /const \[gainDraft, setGainDraft\] = useState\('0'\)/)
  assert.match(arr, /key=\{`panel-gain-\$\{clip\.id\}`\}/)
  assert.match(arr, /const \[pitchShiftDraft, setPitchShiftDraft\] = useState\(0\)/)
  assert.match(arr, /const \[formantShiftDraft, setFormantShiftDraft\] = useState\(0\)/)
  assert.match(arr, /if \(pitchShiftInputRef\.current\) pitchShiftInputRef\.current\.value = '0'/)
  assert.match(arr, /if \(formantShiftInputRef\.current\) formantShiftInputRef\.current\.value = '0'/)
  assert.match(arr, /const response = await authedFetch\(url\)/)
  assert.match(arr, /waveformCache\.current\.delete\(cacheKey\)/)
  assert.match(arr, /if \(!canOpenAudioClipEditor\(track, clip\)\) \{\s*setClipEditorTarget\(null\)/)

  assert.match(css, /\.bdf-subwindow-mixer-wrap \.mixer-panel\.v2-mixer-panel\.is-subwindow \.mixer-strips \{\s*flex: 1 1 auto;\s*overflow-y: auto;\s*overflow-x: hidden;\s*\}/)
})

test('RenderPanel, FlashScorePanel, AddLayerPanel, MusicEnhancerPanel, HandoffPanel flushes and zh-CN translations (H4-1..H4-3)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  const rp = readFileSync(join(frontendDir, 'src/components/RenderPanel.tsx'), 'utf-8')
  const flash = readFileSync(join(frontendDir, 'src/components/FlashScorePanel.tsx'), 'utf-8')
  const addLayer = readFileSync(join(frontendDir, 'src/components/AddLayerPanel.tsx'), 'utf-8')
  const enhancer = readFileSync(join(frontendDir, 'src/components/MusicEnhancerPanel.tsx'), 'utf-8')
  const handoff = readFileSync(join(frontendDir, 'src/components/HandoffPanel.tsx'), 'utf-8')
  const zh = readFileSync(join(frontendDir, 'src/i18n/zhCN/shell.ts'), 'utf-8')

  assert.equal((app.match(/onFlushSave=\{flushPendingSave\}/g) || []).length >= 7, true)
  assert.equal((rp.match(/api\.saveProject\(/g) || []).length, 1, 'RenderPanel should only call api.saveProject inside flushOrSaveProject')
  assert.match(rp, /<HandoffPanel project=\{props\.project\} playheadTicks=\{props\.playheadTicks\} onFlushSave=\{props\.onFlushSave\} \/>/)

  for (const src of [flash, addLayer, enhancer, handoff]) {
    assert.match(src, /onFlushSave\?: \(\) => Promise<boolean>/)
    assert.match(src, /props\.onFlushSave\(\)/)
  }

  for (const key of [
    'Please save the project before applying effects.',
    'Please save the project before exporting.',
    'Please save the project before converting.',
    'Please save the project before baking pitch.',
    'Please save the project before saving or inserting samples.',
    'Please save the project before syncing presets.',
    'Please save the project before generating.',
    'Please save the project before creating handoff artifacts.',
  ]) {
    assert.ok(zh.includes(`'${key}':`), `zhCN/shell.ts missing translation for: ${key}`)
  }
})

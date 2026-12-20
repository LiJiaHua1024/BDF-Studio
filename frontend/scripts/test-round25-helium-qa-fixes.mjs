import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W25-D1: App.tsx input monitor settings channelCount, source disconnect, tempo curve_mid_bpm', () => {
  const app = read('App.tsx')
  assert.match(app, /pt\.curve_mid_bpm \?\? null/)
  assert.match(app, /stream\.getAudioTracks\(\)\[0\]\?\.getSettings\?\.\(\)\.channelCount/)
  assert.match(app, /for \(const node of \[source, \.\.\.inputRoutingNodes, \.\.\.effectNodes, gain, panner, analyser\]\) \{\s*\n\s*try \{ node\?\.disconnect\(\) \} catch \{\}/)
  assert.match(app, /tr\('Input channel \{channel\} is unavailable; this device exposes \{count\} channels'/)
})

test('W25-D2: vocalAutomation clip shell bounds, PianoRoll predictedF0 refresh, editor unmount cleanup, SignatureLane reset', () => {
  const va = read('vocalAutomation.ts')
  assert.match(va, /export function vocalClipAutomationBounds/)
  assert.match(va, /const boundedPoints = bounds/)

  const auto = read('components/AutomationLane.tsx')
  assert.match(auto, /vocalClipAutomationBounds\(track, props\.clipId, lane\)/)
  assert.match(auto, /const clipBounds = vocalClipAutomationBounds\(props\.track, props\.clipId, lane\)/)

  const pr = read('components/PianoRoll.tsx')
  assert.match(pr, /vocalClipAutomationBounds\(props\.track, props\.clipId, 'pitch_cents'\)/)
  assert.match(pr, /function cancelActiveCanvasDrags\(\)/)
  assert.match(pr, /dragScopeRef/)
  assert.match(pr, /clipSwitchedAwayFromActiveDrag/)
  assert.match(pr, /cancelCanvasDragsRef\.current\(\)/)
  assert.doesNotMatch(pr, /if \(!predictedF0 && api\.predictedF0\)/)

  for (const rel of ['components/GeneralMidiEditor.tsx', 'components/ChordLane.tsx', 'components/SignatureLane.tsx']) {
    const src = read(rel)
    assert.match(src, /endTransactionRef\.current\(\)/, `${rel} must close open canvas transactions on unmount`)
  }
  const sig = read('components/SignatureLane.tsx')
  assert.match(sig, /setSelectedBar\(null\)\s*setEditing\(null\)\s*setEditError\(''\)/)
})

test('W25-D3: distinct undo coalescing keys, VideoLane scroll filter, MixerPanel & ArrangementView header hits', () => {
  const app = read('App.tsx')
  assert.match(app, /`track-\$\{trackId\}-\$\{Object\.keys\(patch\)\.sort\(\)\.join\('-'\)\}`/)
  assert.match(app, /`chord-\$\{Object\.keys\(patch\)\.sort\(\)\.join\('-'\)\}`/)
  assert.match(app, /`video-\$\{Object\.keys\(patch\)\.sort\(\)\.join\('-'\)\}`/)

  const video = read('components/VideoLane.tsx')
  assert.match(video, /subscribeTimelineScroll\(\(nextScroll, sourceId\) => \{\s*if \(sourceId === 'piano-roll'\) return/)

  const mixer = read('components/MixerPanel.tsx')
  assert.match(mixer, /vendor === 'all' && tab !== 'chains' \? 'active' : ''/)
  assert.match(mixer, /tab === 'chains' \? 'active' : ''/)
  assert.match(mixer, /\}, \[props\.ownerKind, props\.ownerId\]\)/)
  assert.match(mixer, /if \(projectIdRef\.current !== targetProjectId \|\| projectEpochRef\.current !== epoch\) return/)
  assert.match(mixer, /window\.innerWidth - 176/)

  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /const CLIP_HEADER_BOTTOM = CLIP_TOP_OFFSET \+ CLIP_HEADER_HEIGHT/)
  assert.doesNotMatch(arr, /(?:midiRowY|vocalRowY|audioRowY|hoverRowY) \+ 16/)
})

test('W25-D4: record-error portal, SubWindow cancel error, Welcome grid, DawKnob wheel, Diagnostics i18n, zero zhCN duplicate keys', () => {
  const tb = read('components/TransportBar.tsx')
  assert.match(tb, /recordError && typeof document !== 'undefined' && createPortal\(/)

  const styles = read('styles.css')
  assert.match(styles, /\.record-error \{ position: fixed; top: 47px; right: 12px; z-index: 150; height: 22px; \}/)

  const sub = read('components/SubWindowApp.tsx')
  assert.match(sub, /api\.cancelJob\(job\.id\)[\s\S]{0,160}\.catch\(\(err: any\) => setError/)

  const v2css = read('styles/v2-studio.css')
  assert.match(v2css, /\.first-run-primary-actions > button:last-child:nth-child\(odd\)/)

  const knob = read('components/daw/DawKnob.tsx')
  assert.match(knob, /addEventListener\('wheel', listener, \{ passive: false \}\)/)

  const diag = read('components/SystemDiagnosticsPanel.tsx')
  assert.match(diag, /t\('unknown error'\)/)
  assert.match(diag, /Model checkpoints not ready for:/)

  const files = ['shell.ts', 'tracksMixer.ts', 'editors.ts', 'studioInspector.ts']
  const seen = new Map()
  for (const fn of files) {
    const text = read(`i18n/zhCN/${fn}`)
    text.split(/\r?\n/).forEach((line, idx) => {
      const m = line.match(/^\s*'((?:\\'|[^'])*)':\s*'(?:\\'|[^'])*',?\s*$/)
      if (!m) return
      const key = m[1]
      assert.ok(!seen.has(key), `duplicate zh-CN key '${key}' in ${fn}:${idx + 1} (already in ${seen.get(key)})`)
      seen.set(key, `${fn}:${idx + 1}`)
    })
  }
})

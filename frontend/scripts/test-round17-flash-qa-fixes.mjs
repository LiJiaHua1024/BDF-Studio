import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('Domain 2 editors preserve off-grid tempo ticks, draw automation lines, restore HiDPI scroll, and prevent wheel defaults (W17-D2-01..04)', () => {
  const tempo = readFileSync(join(frontendDir, 'src/components/TempoLane.tsx'), 'utf-8')
  const chord = readFileSync(join(frontendDir, 'src/components/ChordLane.tsx'), 'utf-8')
  const automation = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')
  const pianoRoll = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')

  // W17-D2-01: editing BPM of an off-grid tempo point preserves originalTick
  assert.match(tempo, /const nextTick = originalTick === 0 \? 0 : ticks === originalTick \? originalTick : Math\.max\(minimumPointStep, snap\(ticks\)\)/)

  // W17-D2-04: TempoLane and ChordLane use native { passive: false } wheel listener with preventDefault()
  for (const lane of [tempo, chord]) {
    assert.match(lane, /wheelHandlerRef\.current = \(event: WheelEvent\) => \{\s*event\.preventDefault\(\)/)
    assert.match(lane, /canvas\.addEventListener\('wheel', listener, \{ passive: false \}\)/)
    assert.doesNotMatch(lane, /<canvas[^>]*onWheel=/)
  }

  // W17-D2-02: AutomationLane Line tool renders dashed preview and replaces intermediate points in [lo, hi]
  assert.match(automation, /lineEnd\?: \{ ticks: number; value: number \}/)
  assert.match(automation, /function writeLineSegment\(startTick: number, startValue: number, endTick: number, endValue: number\)/)
  assert.match(automation, /ctx\.setLineDash\(\[4, 3\]\)/)
  assert.match(automation, /if \(tool === 'line'\) \{\s*dragRef\.current\.lineEnd = \{ ticks: tickForX\(pos\.x\), value: valueForY\(pos\.y, pos\.height\) \}\s*drawRef\.current\(\)\s*return\s*\}/)
  assert.match(automation, /writeLineSegment\(dragRef\.current\.lineStart\.ticks, dragRef\.current\.lineStart\.value, endTick, endValue\)/)

  // W17-D2-03: PianoRoll restores native DPR after wheel scrolling via idle timer
  assert.match(pianoRoll, /const scrollIdleTimerRef = useRef<number \| null>\(null\)/)
  assert.match(pianoRoll, /const scheduleScrollIdleRedraw = \(active: boolean\) => \{[\s\S]{0,360}scrollIdleTimerRef\.current = window\.setTimeout\(\(\) => \{\s*scrollIdleTimerRef\.current = null\s*if \(!interactiveScrollActiveRef\.current\) return\s*interactiveScrollActiveRef\.current = false\s*drawRef\.current\(\)\s*\}, 120\)/)
})

test('ArrangementView and MixerPanel enforce frozen track guards and avoid multi-select single-clip divergence (W17-D3-01..04)', () => {
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  const mixer = readFileSync(join(frontendDir, 'src/components/MixerPanel.tsx'), 'utf-8')
  const mixerCss = readFileSync(join(frontendDir, 'src/styles/tracks-mixer-lanes.css'), 'utf-8')

  // W17-D3-01 & W17-D3-02: frozen tracks block pointer drags, stale-freeze creation, and clip mutators
  assert.match(arr, /if \(!track \|\| track\.frozen\) return/)
  assert.match(arr, /if \(!resizeTrack \|\| resizeTrack\.frozen \|\| !clip\) return/)
  assert.match(arr, /function consolidateClips[\s\S]{0,360}frozenOwner[\s\S]{0,160}setClipToolError\(frozenTrackMessage\(frozenOwner\)\)/)
  assert.match(arr, /function duplicateMidiClip[\s\S]{0,220}if \(item\.track\.frozen\)/)
  assert.match(arr, /function splitClip[\s\S]{0,220}if \(owner\?\.frozen\)/)
  assert.match(arr, /if \(selectedTrack\?\.frozen \|\| !rangeSelection\)[\s\S]*|if \(track\.frozen\) \{\s*setClipToolError\(frozenTrackMessage\(track\)\)\s*return\s*\}/)

  // W17-D3-03: single-click whole-clip range selection only applies to single-clip drags
  assert.match(arr, /if \(\(drag\.kind === 'clip' \|\| drag\.kind === 'midi-clip'\) && clickDistance <= 3 && drag\.clipId && \(!drag\.clipOriginals \|\| drag\.clipOriginals\.length <= 1\)\)/)

  // W17-D3-04: MixerPanel EffectsEditor receives locked prop and blocks insert/patch/external plugin mutations
  assert.match(mixer, /<EffectsEditor[\s\S]{0,240}locked=\{Boolean\(fxTrack\?\.frozen\)\}/)
  assert.match(mixer, /const commitEffects = \(effects: EffectInstance\[\]\) => \{\s*if \(props\.locked\) return\s*props\.onChange\(effects\)\s*\}/)
  assert.match(mixer, /const insertExternalPlugin = async \(plugin: PluginDescriptor\) => \{\s*if \(props\.locked\) throw new Error/)
  assert.match(mixer, /className="fx-locked-notice"/)
  assert.match(mixerCss, /\.fx-editor-body\.is-locked/)
})

test('SystemDiagnosticsPanel/RenderPanel resume catalog polling, DawSelect clamps/focuses/Tabs cleanly, and SubWindowApp honors explicit project_switch (W17-D4-01..03)', () => {
  const sys = readFileSync(join(frontendDir, 'src/components/SystemDiagnosticsPanel.tsx'), 'utf-8')
  const render = readFileSync(join(frontendDir, 'src/components/RenderPanel.tsx'), 'utf-8')
  const select = readFileSync(join(frontendDir, 'src/components/daw/DawSelect.tsx'), 'utf-8')
  const primitivesCss = readFileSync(join(frontendDir, 'src/styles/primitives.css'), 'utf-8')
  const sub = readFileSync(join(frontendDir, 'src/components/SubWindowApp.tsx'), 'utf-8')

  // W17-D4-01: resume DiffSinger & SoundFont catalog polling on remount
  assert.match(sys, /ensureSfPollingRef\.current\(sfPollGenRef\.current\)/)
  assert.match(sys, /ensureDsPollingRef\.current\(dsPollGenRef\.current\)/)
  assert.match(render, /ensureDsCatalogPollingRef\.current\(dsPollGenRef\.current\)/)

  // W17-D4-02: DawSelect width clamping, mouse focus retention, and Tab close
  assert.match(select, /const measuredWidth = menuRef\.current\.getBoundingClientRect\(\)\.width/)
  assert.match(select, /function chooseOption[\s\S]{0,120}selectRef\.current\?\.focus\(\)/)
  assert.match(select, /if \(open && event\.key === 'Tab'\) \{\s*setOpen\(false\)\s*return\s*\}/)
  assert.match(select, /onMouseDown=\{event => event\.preventDefault\(\)\}/)
  assert.match(primitivesCss, /\.bdf-select-menu[\s\S]{0,120}max-width:\s*calc\(100vw - 16px\);/)

  // W17-D4-03: explicit project_switch overrides desktop stale localStorage restoration
  assert.match(sub, /const preferRemembered = desktopRestoration && !options\?\.preferExplicit/)
  assert.match(sub, /await loadProjectById\(targetProjectId, \{ preferExplicit: true \}\)/)
})

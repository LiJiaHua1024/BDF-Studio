import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, symlinkSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-interaction-layers-'))
symlinkSync(fileURLToPath(new URL('../node_modules', import.meta.url)), join(outDir, 'node_modules'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/hooks/useDismissibleLayer.ts',
  'src/edgeAutoScroll.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const listeners = new Map()
const addListener = prefix => (type, fn) => listeners.set(`${prefix}:${type}`, fn)
global.document = { addEventListener: addListener('document'), removeEventListener: () => {} }
global.window = { addEventListener: addListener('window'), removeEventListener: () => {} }

const {
  consumeDismissalPointerEvent,
  registerDismissibleLayer,
  shouldConsumeDismissalTarget,
  shouldDismissOnTarget,
} = require(join(outDir, 'hooks', 'useDismissibleLayer.js'))
const {
  edgeAxisScrollVelocity,
  edgeScrollDistancePx,
  ARRANGEMENT_EDGE_SCROLL_MAX_PX_PER_SECOND,
} = require(join(outDir, 'edgeAutoScroll.js'))

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

function eventHarness(target) {
  const calls = []
  return {
    target,
    calls,
    preventDefault() { calls.push('preventDefault') },
    stopPropagation() { calls.push('stopPropagation') },
    stopImmediatePropagation() { calls.push('stopImmediatePropagation') },
  }
}

function layerRegistrations() {
  const closed = []
  const make = (name, extra = {}) => ({
    containers: () => [],
    ignoreSelectors: () => [],
    shouldDismissTarget: () => true,
    closeOnEscape: () => true,
    onClose: reason => closed.push(`${name}:${reason}`),
    ...extra,
  })
  return { closed, make }
}

test('edge autoscroll velocity is eased, signed, clamped, and frame-time based', () => {
  assert.equal(edgeAxisScrollVelocity(200, 400), 0)
  assert.equal(edgeAxisScrollVelocity(28, 400), 0)
  assert.equal(edgeAxisScrollVelocity(372, 400), 0)
  assert.ok(edgeAxisScrollVelocity(0, 400) < 0)
  assert.ok(edgeAxisScrollVelocity(399, 400) > 0)
  assert.equal(edgeAxisScrollVelocity(-100, 400), -ARRANGEMENT_EDGE_SCROLL_MAX_PX_PER_SECOND)
  assert.equal(edgeAxisScrollVelocity(499, 400), ARRANGEMENT_EDGE_SCROLL_MAX_PX_PER_SECOND)
  assert.ok(Math.abs(edgeAxisScrollVelocity(14, 400)) < ARRANGEMENT_EDGE_SCROLL_MAX_PX_PER_SECOND / 2)
  assert.equal(edgeScrollDistancePx(540, 100), 54)
  assert.equal(edgeScrollDistancePx(540, 500), 54)
  assert.equal(edgeScrollDistancePx(540, 0), 0)
})

test('layer coordinator consumes editable canvas dismissal and closes only the topmost layer', () => {
  const { closed, make } = layerRegistrations()
  const unregisterBottom = registerDismissibleLayer(make('bottom'))
  const unregisterTop = registerDismissibleLayer(make('top'))
  const canvasTarget = { closest: selector => selector === 'canvas' ? {} : null }
  assert.equal(shouldConsumeDismissalTarget(canvasTarget), true)
  const event = eventHarness(canvasTarget)
  listeners.get('document:pointerdown')(event)
  assert.deepEqual(closed, ['top:pointer'])
  assert.deepEqual(event.calls, ['preventDefault', 'stopPropagation', 'stopImmediatePropagation'])

  const keyEvent = { key: 'Escape', defaultPrevented: false, ...eventHarness(canvasTarget) }
  listeners.get('window:keydown')(keyEvent)
  assert.deepEqual(closed, ['top:pointer', 'top:escape'])
  const composingEscape = { key: 'Escape', isComposing: true, defaultPrevented: false, ...eventHarness(canvasTarget) }
  listeners.get('window:keydown')(composingEscape)
  const key229Escape = { key: 'Process', keyCode: 229, defaultPrevented: false, ...eventHarness(canvasTarget) }
  listeners.get('window:keydown')(key229Escape)
  assert.deepEqual(closed, ['top:pointer', 'top:escape'])
  unregisterTop()
  const unregisterLocked = registerDismissibleLayer(make('locked', { closeOnEscape: () => false }))
  const lockedEscape = { key: 'Escape', defaultPrevented: false, ...eventHarness(canvasTarget) }
  listeners.get('window:keydown')(lockedEscape)
  assert.deepEqual(closed, ['top:pointer', 'top:escape'])
  assert.deepEqual(lockedEscape.calls, ['preventDefault', 'stopPropagation', 'stopImmediatePropagation'])
  unregisterLocked()
  const secondPointer = eventHarness({ closest: () => null })
  listeners.get('document:pointerdown')(secondPointer)
  assert.deepEqual(closed, ['top:pointer', 'top:escape', 'bottom:pointer'])
  assert.deepEqual(secondPointer.calls, [])
  unregisterBottom()
})

test('layer containers and ignore selectors still protect portal/content interaction', () => {
  const inside = { closest: () => null }
  const portal = { closest: selector => selector === '.bdf-select-menu' ? {} : null }
  const container = { contains: node => node === inside }
  assert.equal(shouldDismissOnTarget(inside, [container], []), false)
  assert.equal(shouldDismissOnTarget(portal, [], ['.bdf-select-menu']), false)
  assert.equal(shouldDismissOnTarget({ closest: () => null }, [container], []), true)
  const event = eventHarness({ closest: () => null })
  consumeDismissalPointerEvent(event)
  assert.deepEqual(event.calls, ['preventDefault', 'stopPropagation', 'stopImmediatePropagation'])
})

test('transient layer inventory, imperative media indicator, edge autoscroll, and track-name title are structurally wired', () => {
  const arrangement = read('../src/components/ArrangementView.tsx')
  assert.match(arrangement, /useDismissibleLayer\(Boolean\(menu\)/)
  assert.match(arrangement, /useDismissibleLayer\(Boolean\(clipEditorMenu\)/)
  assert.match(arrangement, /onDragEnter=\{onMediaDragOver\}/)
  assert.match(arrangement, /showMediaDropIndicator/)
  assert.match(arrangement, /event\.altKey \? rawTicks : snapMusicalTicks\(rawTicks\)/)
  assert.match(arrangement, /mediaDropIndicatorRef.*hidden/s)
  assert.doesNotMatch(arrangement, /useState<\{ x: number; y: number; height: number \} \| null>/)
  assert.match(arrangement, /edgeAxisScrollVelocity/)
  assert.match(arrangement, /edgeScrollApplyRef\.current/)
  assert.match(arrangement, /arrangementDragUpdateRef\.current\(pointerPosition\.clientX/)
  assert.match(arrangement, /systemGenerated: false, sourceId: 'arrangement-edge-scroll'/)
  assert.match(arrangement, /onPointerCancel=\{onPointerCancel\}/)

  const trackList = read('../src/components/TrackList.tsx')
  for (const pattern of [
    /useDismissibleLayer\(Boolean\(menu\)/,
    /useDismissibleLayer\(lanesMenuOpen/,
    /useDismissibleLayer\(addMenuOpen/,
    /useDismissibleLayer\(Boolean\(doublesTrackId\)/,
    /useDismissibleLayer\(Boolean\(harmonyTrackId\)/,
    /title=\{track\.name\}/,
  ]) assert.match(trackList, pattern)

  const transport = read('../src/components/TransportBar.tsx')
  for (const pattern of [
    /useDismissibleLayer\(managerOpen/,
    /useDismissibleLayer\(importMenuOpen/,
    /useDismissibleLayer\(recordPrefsOpen/,
    /useDismissibleLayer\(recordChoiceOpen/,
  ]) assert.match(transport, pattern)

  const mixer = read('../src/components/MixerPanel.tsx')
  assert.match(mixer, /useDismissibleLayer\(Boolean\(chipMenu\)/)
  assert.match(mixer, /useDismissibleLayer\(Boolean\(saveChainDraft\)/)
  assert.match(mixer, /useDismissibleLayer\(true, props\.onClose, modalRef\)/)

  assert.match(read('../src/components/ChordLane.tsx'), /useDismissibleLayer\(Boolean\(menu\)/)
  assert.match(read('../src/components/ChordLane.tsx'), /useDismissibleLayer\(Boolean\(selected\)/)
  assert.match(read('../src/components/PianoRoll.tsx'), /useDismissibleLayer\(Boolean\(batchLyricEditor\)/)
  assert.match(read('../src/components/TempoLane.tsx'), /useDismissibleLayer\(Boolean\(menu\)/)
  assert.match(read('../src/components/daw/DawSelect.tsx'), /useDismissibleLayer\(open/)
  assert.match(read('../src/components/daw/DawModal.tsx'), /useDismissibleLayer\(props\.open/)
  const app = read('../src/App.tsx')
  assert.match(app, /shouldConsumeDismissalTarget\(target\).*consumeDismissalPointerEvent\(event\)/s)
  assert.match(app, /!options\?\.systemGenerated[\s\S]*setFollowSuspended\(true\)/)
})

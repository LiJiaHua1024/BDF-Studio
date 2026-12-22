import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-gm-controller-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/gmControllerLanes.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })
const moduleUnderTest = require(join(outDir, 'gmControllerLanes.js'))
const {
  buildControllerClipboard,
  controllerClipboardLayers,
  lanesWithControllerKeysVisible,
  normalizeControllerLanes,
} = moduleUnderTest

test('buildControllerClipboard preserves synchronized multi-lane relative timing', () => {
  const clipboard = buildControllerClipboard([
    { key: 'cc64', id: 'b', tick: 480, value: 90 },
    { key: 'pitch_bend', id: 'a', tick: 240, value: -4000 },
    { key: 'cc64', id: 'c', tick: 240, value: 20 },
    { key: 'pitch_bend', id: 'd', tick: 480, value: 4000 },
  ], 'cc64')
  assert.equal(clipboard.key, 'cc64')
  assert.equal(clipboard.spanTicks, 240)
  assert.deepEqual(clipboard.points, [
    { tick: 0, value: 20 },
    { tick: 240, value: 90 },
  ])
  assert.deepEqual(clipboard.layers.find(layer => layer.key === 'pitch_bend').points, [
    { tick: 0, value: -4000 },
    { tick: 240, value: 4000 },
  ])
})

test('controllerClipboardLayers falls back to legacy single-lane clipboard shape', () => {
  assert.deepEqual(controllerClipboardLayers({ key: 'cc1', points: [{ tick: 0, value: 12 }], spanTicks: 0 }), [
    { key: 'cc1', points: [{ tick: 0, value: 12 }] },
  ])
})

test('normalizeControllerLanes bounds height and invalid keys deterministically', () => {
  assert.deepEqual(normalizeControllerLanes([
    { id: 'lane_a', key: 'cc64', height: 500 },
    { id: 'lane_b', key: 'not-a-controller', height: 1 },
  ]), [
    { id: 'lane_a', key: 'cc64', height: 120 },
    { id: 'lane_b', key: 'velocity', height: 52 },
  ])
  assert.equal(normalizeControllerLanes([]), null)
})

test('lanesWithControllerKeysVisible adds or replaces lanes without dropping wanted keys', () => {
  const added = lanesWithControllerKeysVisible([{ id: 'lane_v', key: 'velocity', height: 78 }], ['pitch_bend', 'cc64'], 'lane_v', () => 'lane_new')
  assert.deepEqual(added.map(lane => lane.key), ['velocity', 'pitch_bend', 'cc64'])

  const replaced = lanesWithControllerKeysVisible([
    { id: 'lane_v', key: 'velocity', height: 78 },
    { id: 'lane_pb', key: 'pitch_bend', height: 78 },
    { id: 'lane_cc1', key: 'cc1', height: 78 },
  ], ['pitch_bend', 'cc64'], 'lane_v', () => 'lane_new')
  assert.deepEqual(replaced.map(lane => lane.key), ['velocity', 'pitch_bend', 'cc64'])
  assert.equal(replaced[2].id, 'lane_cc1')
})

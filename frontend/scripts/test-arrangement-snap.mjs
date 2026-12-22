import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-arrangement-snap-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/arrangementSnap.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const { chooseArrangementSnapDelta } = require(join(outDir, 'arrangementSnap.js'))

test('off-grid object edge wins when closer than the musical grid target', () => {
  const result = chooseArrangementSnapDelta({
    rawDeltaTicks: 1008,
    gridDeltaTicks: 960,
    thresholdTicks: 34,
    snappingEnabled: true,
    movingEdges: [{ ticks: 0 }, { ticks: 240 }],
    referenceEdges: [{ ticks: 1000 }, { ticks: 1480 }],
  })
  assert.equal(result.deltaTicks, 1000)
  assert.equal(result.guideTicks, 1000)
  assert.equal(result.source, 'object')
})

test('musical grid wins when it is closer than an in-threshold object edge', () => {
  const result = chooseArrangementSnapDelta({
    rawDeltaTicks: 962,
    gridDeltaTicks: 960,
    thresholdTicks: 34,
    snappingEnabled: true,
    movingEdges: [{ ticks: 0 }, { ticks: 240 }],
    referenceEdges: [{ ticks: 990 }],
  })
  assert.equal(result.deltaTicks, 960)
  assert.equal(result.guideTicks, null)
  assert.equal(result.source, 'grid')
})

test('object candidates beyond the pixel-derived threshold are rejected', () => {
  const result = chooseArrangementSnapDelta({
    rawDeltaTicks: 940,
    gridDeltaTicks: 960,
    thresholdTicks: 34,
    snappingEnabled: true,
    movingEdges: [{ ticks: 0 }],
    referenceEdges: [{ ticks: 1000 }],
  })
  assert.equal(result.deltaTicks, 960)
  assert.equal(result.guideTicks, null)
})

test('temporary bypass returns exact rounded raw movement and no guide', () => {
  const result = chooseArrangementSnapDelta({
    rawDeltaTicks: 42.6,
    gridDeltaTicks: 0,
    thresholdTicks: 34,
    snappingEnabled: false,
    movingEdges: [{ ticks: 1000 }],
    referenceEdges: [{ ticks: 1000 }],
  })
  assert.equal(result.deltaTicks, 43)
  assert.equal(result.guideTicks, null)
  assert.equal(result.source, 'raw')
})

test('every moving start/end edge participates and moving clips are not self-targets by construction', () => {
  const result = chooseArrangementSnapDelta({
    rawDeltaTicks: 756,
    gridDeltaTicks: 720,
    thresholdTicks: 34,
    snappingEnabled: true,
    movingEdges: [{ ticks: 0 }, { ticks: 240 }],
    referenceEdges: [{ ticks: 1000 }],
  })
  assert.equal(result.deltaTicks, 760, 'moving end 240 + 760 aligns exactly to reference start 1000')
  assert.equal(result.guideTicks, 1000)
})

test('snap-off mode also uses exact raw movement rather than object snapping', () => {
  const result = chooseArrangementSnapDelta({
    rawDeltaTicks: 1008.2,
    gridDeltaTicks: 1008,
    thresholdTicks: 34,
    snappingEnabled: false,
    movingEdges: [{ ticks: 0 }],
    referenceEdges: [{ ticks: 1000 }],
  })
  assert.equal(result.deltaTicks, 1008)
  assert.equal(result.guideTicks, null)
  assert.equal(result.source, 'raw')
})

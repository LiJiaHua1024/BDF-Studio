import assert from 'node:assert/strict'
import { mkdtempSync, symlinkSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-tooltip-'))
symlinkSync(fileURLToPath(new URL('../node_modules', import.meta.url)), join(outDir, 'node_modules'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/components/daw/tooltipUtils.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  isShortcutBadgeText,
  parseTooltipContent,
  computeTooltipPosition,
} = require(join(outDir, 'tooltipUtils.js'))

test('parseTooltipContent splits em-dash and parenthesized keyboard shortcuts without mangling prose', () => {
  assert.deepEqual(parseTooltipContent('Copy — Ctrl+C'), { label: 'Copy', shortcut: 'Ctrl+C' })
  assert.deepEqual(parseTooltipContent('Loop — Ctrl/⌘+Alt+L'), { label: 'Loop', shortcut: 'Ctrl/⌘+Alt+L' })
  assert.deepEqual(parseTooltipContent('Redo — Ctrl/⌘+Shift+Z / Ctrl/⌘+Y'), { label: 'Redo', shortcut: 'Ctrl/⌘+Shift+Z / Ctrl/⌘+Y' })
  assert.deepEqual(parseTooltipContent('Lyrics… — L'), { label: 'Lyrics…', shortcut: 'L' })
  assert.deepEqual(parseTooltipContent('混音台 — M'), { label: '混音台', shortcut: 'M' })
  assert.deepEqual(parseTooltipContent('Paste at playhead (Ctrl+V)'), { label: 'Paste at playhead', shortcut: 'Ctrl+V' })
  assert.deepEqual(parseTooltipContent('Play / Pause (Space)'), { label: 'Play / Pause', shortcut: 'Space' })

  // Non-shortcut parentheticals and multi-clause tool tips remain intact.
  assert.deepEqual(parseTooltipContent('BDF Studio (Local)'), { label: 'BDF Studio (Local)', shortcut: null })
  assert.deepEqual(
    parseTooltipContent('Note Brush (B); drag to draw, hold Ctrl/⌘ for off-grid editing'),
    { label: 'Note Brush (B); drag to draw, hold Ctrl/⌘ for off-grid editing', shortcut: null },
  )
  assert.deepEqual(parseTooltipContent('   '), { label: '', shortcut: null })
  assert.equal(isShortcutBadgeText('Local'), false)
  assert.equal(isShortcutBadgeText('Ctrl/⌘+Shift+Z'), true)
})

test('computeTooltipPosition places top-bar anchors below, bottom-bar anchors above, and clamps near edges', () => {
  const viewport = { width: 1400, height: 900 }
  const tip = { width: 180, height: 30 }

  // Top-right titlebar control: must place below and clamp inside right margin, arrow shifts right.
  const topRight = computeTooltipPosition(
    { left: 1368, top: 8, right: 1396, bottom: 34, width: 28, height: 26 },
    tip,
    viewport,
  )
  assert.equal(topRight.placement, 'bottom')
  assert.equal(topRight.top, 42)
  assert.equal(topRight.left, 1212)
  assert.ok(topRight.left + tip.width <= viewport.width - 8)
  assert.ok(topRight.arrowLeft > tip.width - 20 && topRight.arrowLeft <= tip.width - 12)

  // Bottom floating dock control: must flip above so it stays fully visible.
  const bottomCenter = computeTooltipPosition(
    { left: 680, top: 852, right: 716, bottom: 888, width: 36, height: 36 },
    tip,
    viewport,
  )
  assert.equal(bottomCenter.placement, 'top')
  assert.equal(bottomCenter.top, 814)
  assert.equal(bottomCenter.left, 608)
  assert.equal(bottomCenter.arrowLeft, 90)

  // Left-edge sidebar button: clamps to left margin.
  const leftEdge = computeTooltipPosition(
    { left: 4, top: 200, right: 32, bottom: 228, width: 28, height: 28 },
    tip,
    viewport,
  )
  assert.equal(leftEdge.left, 8)
  assert.equal(leftEdge.arrowLeft, 12)
})

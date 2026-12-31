import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const srcDir = join(__dirname, '..', 'src')
const read = rel => readFileSync(join(srcDir, rel), 'utf8')

test('W22-D3-01: ArrangementView anchors loop body, repaintRange, and snapGuideTicks to bodyTopY below sticky ruler', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /const bodyTopY = arrangementScrollTop \+ RULER_HEIGHT/)
  assert.match(
    arr,
    /ctx\.fillRect\(sx, bodyTopY, ex - sx, Math\.max\(0, height - bodyTopY\)\)/,
  )
  assert.match(
    arr,
    /ctx\.strokeRect\(sx, bodyTopY, ex - sx, Math\.max\(0, height - bodyTopY\)\)[\s\S]*const repaintLabelStart = Math\.max\(LABEL_WIDTH \+ 5, sx \+ 5\)[\s\S]*const badgeY = loopBlocksRuler \? Math\.max\(bodyTopY \+ 4, height - 20\) : arrangementScrollTop \+ 4[\s\S]*ctx\.fillText\(labelText, finalX \+ 5, badgeY \+ 8/,
  )
  assert.match(arr, /ctx\.moveTo\(guideX, bodyTopY\)\s*ctx\.lineTo\(guideX, height\)/)
})

test('W22-D3-02: ArrangementView bounds grid lines and vocal/MIDI clip left edges at LABEL_WIDTH', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /if \(x >= LABEL_WIDTH && x <= width\) subXs\.push\(x\)/)
  assert.match(arr, /if \(x >= LABEL_WIDTH && x <= width\) barXs\.push\(x\)/)
  assert.match(arr, /if \(x >= LABEL_WIDTH && x <= width\) beatXs\.push\(x\)/)
  assert.match(arr, /const offscreenEdge = x < LABEL_WIDTH \|\| x \+ w > width/)
  assert.match(arr, /const offscreenMidiEdge = x < LABEL_WIDTH \|\| x \+ w > width/)
})

test('main.tsx preserves right-click copy on copyable desktop log/error targets', () => {
  const main = read('main.tsx')
  assert.match(main, /import \{ isCopyableContextMenuTarget \} from '\.\/clipboard'/)
  assert.match(main, /if \(isCopyableContextMenuTarget\(target\)\) return/)
})

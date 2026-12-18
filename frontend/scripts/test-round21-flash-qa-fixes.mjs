import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const srcDir = join(__dirname, '..', 'src')
const read = rel => readFileSync(join(srcDir, rel), 'utf8')

test('W21-D2-01: ChordLane uses stable capture-phase keydown handler and stops single-chord/delete leakage', () => {
  const chord = read('components/ChordLane.tsx')
  assert.match(chord, /const chordKeyHandlerRef = useRef<\(event: KeyboardEvent\) => void>\(\(\) => \{\}\)/)
  assert.match(chord, /chordKeyHandlerRef\.current = \(event: KeyboardEvent\) => \{[\s\S]*if \(event\.defaultPrevented \|\| isImeComposing\(event\)/)
  assert.match(chord, /if \(selected\.chordId\) \{[\s\S]*if \(!clip\) return[\s\S]*if \(clip\.chords\.length <= 1\) \{[\s\S]*event\.preventDefault\(\)[\s\S]*event\.stopImmediatePropagation\(\)[\s\S]*return[\s\S]*\}[\s\S]*event\.preventDefault\(\); event\.stopImmediatePropagation\(\)/)
  assert.match(chord, /track\.clips = track\.clips\.filter\(clip => clip\.id !== selected\.clipId\)[\s\S]*setSelected\(null\)[\s\S]*event\.preventDefault\(\); event\.stopImmediatePropagation\(\)/)
  assert.match(chord, /useEffect\(\(\) => \{\s*const listener = \(event: KeyboardEvent\) => chordKeyHandlerRef\.current\(event\)\s*window\.addEventListener\('keydown', listener, true\)\s*return \(\) => window\.removeEventListener\('keydown', listener, true\)\s*\}, \[\]\)/)
})

test('W21-D2-02: GeneralMidiEditor toggles additive selection cleanly and clears pendingAdditiveNoteRef on frozen tracks', () => {
  const gm = read('components/GeneralMidiEditor.tsx')
  assert.match(
    gm,
    /if \(additive\) \{[\s\S]*const wasSelected = activeSelectedNoteIds\.includes\(hit\.note\.id\)[\s\S]*if \(isTrackFrozen\) \{[\s\S]*pendingAdditiveNoteRef\.current = null[\s\S]*setSelectedNoteIds\(wasSelected \? activeSelectedNoteIds\.filter\(id => id !== hit\.note\.id\) : \[\.\.\.activeSelectedNoteIds, hit\.note\.id\]\)[\s\S]*\}/,
  )
  assert.match(
    gm,
    /pendingAdditiveNoteRef\.current = null\s*dragRef\.current = null\s*props\.endTransaction\(\)\s*\} else if \(pendingAdditiveNoteRef\.current\) \{\s*pendingAdditiveNoteRef\.current = null\s*\}/,
  )
})

test('W21-D3-01: ArrangementView rippleDeleteSelectedTimeRange fails fast locally when any track is frozen', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(
    arr,
    /async function rippleDeleteSelectedTimeRange\(\) \{[\s\S]*if \(endTicks <= startTicks\) return[\s\S]*const frozenTrack = props\.project\.tracks\.find\(track => track\.frozen\)[\s\S]*if \(frozenTrack\) \{[\s\S]*setClipToolError\(frozenTrackMessage\(frozenTrack\)\)[\s\S]*setMenu\(null\)[\s\S]*return[\s\S]*\}[\s\S]*props\.beginTransaction\(\)/,
  )
})

test('W21-D3-02: ArrangementView clips marquee/rangeSelection/vocalRangeDragPreview, ruler bars, loopRange, and repaintRange to LABEL_WIDTH', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(
    arr,
    /if \(\(rangeSelection && rangeSelection\.endTicks > rangeSelection\.startTicks\) \|\| vocalRangeDragPreview \|\| marquee\) \{[\s\S]*ctx\.save\(\)[\s\S]*ctx\.beginPath\(\)[\s\S]*ctx\.rect\(LABEL_WIDTH, RULER_HEIGHT, Math\.max\(0, width - LABEL_WIDTH\), Math\.max\(0, height - RULER_HEIGHT\)\)[\s\S]*ctx\.clip\(\)[\s\S]*ctx\.restore\(\)/,
  )
  assert.match(
    arr,
    /if \(previewIndex === 0 && ex - Math\.max\(LABEL_WIDTH, sx\) > 58\) \{[\s\S]*Math\.max\(LABEL_WIDTH \+ 5, sx \+ 5\)/,
  )
  assert.match(
    arr,
    /ctx\.save\(\)\s*ctx\.beginPath\(\)\s*ctx\.rect\(LABEL_WIDTH, 0, Math\.max\(0, width - LABEL_WIDTH\), height\)\s*ctx\.clip\(\)[\s\S]*props\.loopRange[\s\S]*props\.repaintRange[\s\S]*ctx\.restore\(\)/,
  )
})

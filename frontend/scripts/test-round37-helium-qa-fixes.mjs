import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W37-D1: App marks failed pre-scheduled loop boundary and cleans up uncommitted master/graph on throw', () => {
  const app = read('App.tsx')
  assert.match(app, /const pendingLoopRestart = useRef<\{ startTicks: number; endTicks: number; boundaryClock: number; scheduling: boolean; failed\?: boolean \} \| null>\(null\)/)
  assert.match(app, /pendingRestart\.scheduling = false\s*\n\s*pendingRestart\.failed = true/)
  assert.match(app, /const cleanupUncommittedGraph = \(\) => \{/)
  assert.match(app, /effectChainTail\(ctx, masterPreFader, targetProject\.master_effects, masterEffectNodes, meterOwner\)\.connect\(masterInput\)/)
  assert.match(app, /if \(graphCommitted\) \{\s*\n\s*stopPlaybackAudioRef\.current\(\)[\s\S]{0,120}\} else \{\s*\n\s*cleanupUncommittedGraph\(\)/)
})

test('W37-D2: Non-inverting phoneme boundary clamps, PianoRoll paste hover scoping, GeneralMidiEditor rightPressRef guard & reset', () => {
  for (const rel of ['components/PianoRoll.tsx', 'components/AutomationLane.tsx']) {
    const src = read(rel)
    assert.match(src, /const pairSpan = Math\.max\(0, rightEnd - left\.start_ms\)/)
    assert.match(src, /const effectiveMin = Math\.min\(minimum, pairSpan \/ 2\)/)
    assert.match(src, /const effectiveUpper = Math\.min\(fixedEnd, Math\.max\(lower, rawUpper\)\)/)
    assert.match(src, /const effectiveLower = Math\.min\(lower, effectiveUpper\)/)
    assert.match(src, /const minEnd = Math\.min\(maxEnd, last\.start_ms \+ minimum\)/)
  }

  const pr = read('components/PianoRoll.tsx')
  assert.match(pr, /const hoveringOtherPastePanel = Boolean\(/)
  assert.match(pr, /if \(hoveringOtherPastePanel && !pianoHoverRef\.current\) return/)

  const gm = read('components/GeneralMidiEditor.tsx')
  assert.match(gm, /if \(event\.button === 2 && !dragRef\.current && !controlDragRef\.current && !controlMarqueeRef\.current && !noteMarqueeRef\.current\)/)
  assert.ok((gm.match(/rightPressRef\.current = null/g) || []).length >= 4)
})

test('W37-D3: ArrangementView beginWarpMarkerDrag button-0 guard, TransportBar tempoDragRef reset, MixerPanel button-0 guards', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /function beginWarpMarkerDrag[\s\S]{0,220}if \(event\.button !== 0 \|\| !clip\.warp_active \|\| isTrackFrozen\(targetItem\.trackId\)\) return/)

  const tb = read('components/TransportBar.tsx')
  assert.match(tb, /tempoDragRef\.current = null\s*\n\s*suppressTempoClickRef\.current = false/)

  const mixer = read('components/MixerPanel.tsx')
  assert.match(mixer, /aria-label=\{t\('interactive EQ spectrum graph'\)\}\s*\n\s*onPointerDown=\{event => \{\s*\n\s*if \(event\.button !== 0\) return/)
  assert.match(mixer, /className="comp-meter-lane input"[\s\S]{0,140}onPointerDown=\{event => \{\s*\n\s*if \(event\.button !== 0\) return/)
  assert.match(mixer, /onPointerDown=\{event => \{\s*\n\s*if \(event\.button !== 0 \|\| locked\) return/)
})

test('W37-D4: SystemDiagnosticsPanel & RenderPanel catalog poll seqs, DawSelect disabled close, RenderPanel flushOrSaveProject guards', () => {
  const diag = read('components/SystemDiagnosticsPanel.tsx')
  assert.match(diag, /const pollSeq = \+\+sfRefreshSeqRef\.current/)
  assert.match(diag, /if \(!mountedRef\.current \|\| sfPollGenRef\.current !== mountGen \|\| sfRefreshSeqRef\.current !== pollSeq\) return/)
  assert.match(diag, /const pollSeq = \+\+dsRefreshSeqRef\.current/)
  assert.match(diag, /if \(!mountedRef\.current \|\| dsPollGenRef\.current !== mountGen \|\| dsRefreshSeqRef\.current !== pollSeq\) return/)

  const rp = read('components/RenderPanel.tsx')
  assert.match(rp, /const dsCatalogRefreshSeqRef = useRef\(0\)/)
  assert.match(rp, /dsCatalogRefreshSeqRef\.current !== catalogSeq/)
  assert.match(rp, /dsCatalogRefreshSeqRef\.current !== pollSeq/)
  assert.equal((rp.match(/if \(!isCurrentProject\(\)\) return/g) || []).length, 9)

  const sel = read('components/daw/DawSelect.tsx')
  assert.match(sel, /useEffect\(\(\) => \{\s*\n\s*if \(props\.disabled && open\) setOpen\(false\)\s*\n\s*\}, \[props\.disabled, open\]\)/)
  assert.match(sel, /if \(props\.disabled \|\| option\.disabled\) return/)
})

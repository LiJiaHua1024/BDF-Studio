import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W38-D1: App recovers cleanly from post-commit throw in deferred loop-restart schedulePlayback', () => {
  const app = read('App.tsx')
  assert.match(app, /lastFailedTeardownGen\?: number \| null/)
  assert.match(app, /playback\.current\.generation \+= 1\s*\n\s*playback\.current\.lastFailedTeardownGen = null/)
  assert.match(app, /if \(graphCommitted\) \{\s*\n\s*stopPlaybackAudioRef\.current\(\)\s*\n\s*playback\.current\.lastFailedTeardownGen = playback\.current\.generation/)
  assert.match(app, /const loopGen = playback\.current\.generation/)
  assert.match(app, /playback\.current\.lastFailedTeardownGen === playback\.current\.generation\s*\n\s*&& playback\.current\.generation === loopGen \+ 1\s*\n\s*&& !playback\.current\.ctx\s*\n\s*&& !playback\.current\.starting/)
  assert.match(app, /playback\.current\.lastFailedTeardownGen = null\s*\n\s*setPlaying\(false\)\s*\n\s*cancelAnimationFrame\(playback\.current\.raf\)\s*\n\s*setError\(err\?\.message \|\| String\(err\)\)/)
})

test('W38-D2: GeneralMidiEditor and PianoRoll guard final button-0 pointer capture release', () => {
  const gm = read('components/GeneralMidiEditor.tsx')
  assert.match(gm, /else if \(pendingAdditiveNoteRef\.current\) \{\s*\n\s*pendingAdditiveNoteRef\.current = null\s*\n\s*\}\s*\n\s*if \(!dragRef\.current && !controlDragRef\.current && !controlMarqueeRef\.current && !noteMarqueeRef\.current && event\.buttons === 0\) \{\s*\n\s*releasePointerCaptureSafe\(event\.pointerId\)\s*\n\s*\}/)

  const pr = read('components/PianoRoll.tsx')
  assert.match(pr, /dragRef\.current = null\s*\n\s*setMarquee\(null\)\s*\n\s*if \(!hasActivePianoDrag\(\) && event\.buttons === 0\) \{\s*\n\s*if \(canvasRef\.current\?\.hasPointerCapture\?\.\(event\.pointerId\)\) \{\s*\n\s*canvasRef\.current\.releasePointerCapture\(event\.pointerId\)\s*\n\s*\}\s*\n\s*\}/)
})

test('W38-D4: DawSelect button-0 guard, DawAudioPlayer pointerId & cancel isolation, catalog poll catch seq guards', () => {
  const sel = read('components/daw/DawSelect.tsx')
  assert.match(sel, /onMouseDown=\{event => \{\s*\n\s*if \(event\.button !== 0 \|\| props\.disabled\) return/)

  const player = read('components/daw/DawAudioPlayer.tsx')
  assert.match(player, /const seekingPointerIdRef = useRef<number \| null>\(null\)/)
  assert.match(player, /if \(seekingPointerIdRef\.current === null\) setCurrentTime\(el\.currentTime \|\| 0\)/)
  assert.match(player, /if \(event\.button !== 0 \|\| disabled \|\| !duration \|\| seekingPointerIdRef\.current !== null\) return/)
  assert.match(player, /if \(seekingPointerIdRef\.current !== event\.pointerId\) return\s*\n\s*seekToClientX\(event\.clientX\)/)
  assert.match(player, /function onTrackPointerUp[\s\S]{0,120}if \(event\.button !== 0 \|\| seekingPointerIdRef\.current !== event\.pointerId\) return/)
  assert.match(player, /function onTrackPointerCancel[\s\S]{0,120}if \(seekingPointerIdRef\.current !== event\.pointerId\) return/)
  assert.match(player, /onPointerCancel=\{onTrackPointerCancel\}/)

  const diag = read('components/SystemDiagnosticsPanel.tsx')
  assert.match(diag, /if \(!mountedRef\.current \|\| sfPollGenRef\.current !== mountGen \|\| sfRefreshSeqRef\.current !== pollSeq\) return\s*\n\s*sfTrackedRef\.current\.clear\(\)/)
  assert.match(diag, /if \(!mountedRef\.current \|\| dsPollGenRef\.current !== mountGen \|\| dsRefreshSeqRef\.current !== pollSeq\) return\s*\n\s*dsTrackedRef\.current\.clear\(\)/)

  const rp = read('components/RenderPanel.tsx')
  assert.match(rp, /if \(!mountedRef\.current \|\| dsPollGenRef\.current !== mountGen \|\| dsCatalogRefreshSeqRef\.current !== pollSeq\) return\s*\n\s*dsCatalogTrackedRef\.current\.clear\(\)/)
})

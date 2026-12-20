import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const frontendDir = path.resolve(__dirname, '..')
const srcDir = path.resolve(frontendDir, 'src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

const require = createRequire(import.meta.url)
const outDir = fs.mkdtempSync(path.join(tmpdir(), 'bdf-round27-fixes-'))
execFileSync(process.execPath, [
  path.join(frontendDir, 'node_modules/typescript/bin/tsc'),
  'src/vocalAssist.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: frontendDir, stdio: 'inherit' })
const { resolveEffectiveControlMode } = require(path.join(outDir, 'vocalAssist.js'))
test.after(() => fs.rmSync(outDir, { recursive: true, force: true }))

test('W27-D1-05: resolveEffectiveControlMode ignores pitch_modulation-only notes to match SoulX', () => {
  const track = {
    id: 'trk_1',
    name: 'Lead',
    type: 'vocal',
    language: 'zh',
    vocal_control_mode: 'auto',
    notes: [
      { id: 'n1', start_ticks: 0, duration_ticks: 480, pitch: 60, lyric: 'la', velocity: 90, pitch_modulation: 0.5, phonemes: [], pitch_curve: [], techniques: [] },
    ],
    vocal_clips: [],
    clips: [],
    breaths: [],
    automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
  }
  const result = resolveEffectiveControlMode(track)
  assert.equal(result.effective, 'score')

  track.notes[0].vibrato = { depth_cents: 25, rate_hz: 5.5, onset_ratio: 0.2 }
  assert.equal(resolveEffectiveControlMode(track).effective, 'melody')
})

test('W27-D1-01..06: App.tsx transaction signature, fade clamping, clock recovery, MIDI take fields, stall matching', () => {
  const app = read('App.tsx')
  assert.match(app, /if \(undoTransactionSignature\(deferred\) === undoTransactionSignature\(current\)\)/)
  assert.match(app, /const effectiveDurationTicks = item\.sourceDurationTicks != null/)
  assert.match(app, /const clampedFadeInTicks = Math\.min\(Math\.max\(0, item\.fadeInTicks \|\| 0\), effectiveDurationTicks\)/)
  assert.match(app, /restart\(true\)/)
  assert.match(app, /vocal_engine: track\.vocal_engine/)
  assert.match(app, /diffsinger_speaker_mix: track\.diffsinger_speaker_mix \? \{ \.\.\.track\.diffsinger_speaker_mix \} : undefined/)
  assert.match(app, /vocal_control_mode: track\.vocal_control_mode/)
  assert.match(app, /vocal_pitch_shift: track\.vocal_pitch_shift/)
  assert.match(app, /vocal_auto_shift: track\.vocal_auto_shift/)
  assert.match(app, /function isClockStallError\(msg: string\): boolean/)
  assert.match(app, /自动恢复后音频输出时钟再次停滞/)
  assert.match(app, /setError\(current => isClockStallError\(current\) \? '' : current\)/)
})

test('W27-D2-01..03: PianoRoll button guard, TempoLane notice preserve, AutomationLane boundary curve', () => {
  const piano = read('components/PianoRoll.tsx')
  assert.match(piano, /if \(event\.button !== 0\) return\s*\n\s*if \(hasActivePianoDrag\(\)\) return\s*\n\s*setMenu\(null\)/)
  assert.match(piano, /function hasActivePianoDrag\(\) \{[\s\S]{0,400}pitchStrokeRef\.current[\s\S]{0,400}pitchEraseRef\.current/)

  const tempo = read('components/TempoLane.tsx')
  assert.match(tempo, /const preserveTempoNoticeRef = useRef\(false\)/)
  assert.match(tempo, /preserveTempoNoticeRef\.current = shift > 0/)

  const auto = read('components/AutomationLane.tsx')
  assert.match(auto, /const preceding = \[\.\.\.source\]\.reverse\(\)\.find\(point => point\.ticks < tick\)/)
  assert.match(auto, /curve: preceding\?\.curve \|\| 'linear'/)
})

test('W27-D3-01..04: ArrangementView ripple delete, async project guards, sticky ruler corner & VideoLane reset', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /if \(pos\.y >= arrangementScrollTop && pos\.y < arrangementScrollTop \+ RULER_HEIGHT && pos\.x < LABEL_WIDTH\) return/)
  assert.match(arr, /const rippleLanePoints = <T extends \{ ticks: number \}>/)
  assert.match(arr, /rippleLanePoints\(project\.tempo_map, interval\.start, interval\.end, ripple, true\)/)
  assert.match(arr, /if \(project\.chord_track\?\.clips\?\.length\)/)
  assert.match(arr, /cutAudioClipRangeLocal\(clip, interval\.start, interval\.end\)/)
  assert.match(arr, /cutMidiClipRangeLocal\(clip, interval\.start, interval\.end\)/)
  assert.doesNotMatch(arr, /if \(minNoteStart < vocalClip\.start_ticks\)/)
  assert.match(arr, /const response = await api\.resizeVocalClip\(targetProjectId, drag\.trackId, drag\.clipId!, startTicks, endTicks\)/)
  assert.match(arr, /if \(projectIdRef\.current === targetProjectId\) setClipProcessing\(''\)/)

  const video = read('components/VideoLane.tsx')
  assert.match(video, /useEffect\(\(\) => \{\s*setActionError\(''\)\s*setBusy\(false\)[\s\S]{0,200}\}, \[props\.project\.id\]\)/)
  assert.match(video, /if \(projectRef\.current\.id === targetProjectId && projectEpochRef\.current === epoch\) setBusy\(false\)/)
})

test('W27-D4-01..06: shared eventStream singleton, TransportBar latency ref, FlashScore reset, DawSelect, ContextMenu, DraftNumberInput', () => {
  const stream = read('eventStream.ts')
  assert.match(stream, /export function subscribeServerEvent/)
  assert.match(stream, /export function subscribeServerEvents/)
  assert.match(stream, /whenAuthSessionReady\(\)\.then\(/)
  assert.match(stream, /window\.addEventListener\('pagehide', onPageHide\)/)
  assert.match(stream, /window\.addEventListener\('pageshow', onPageShow\)/)
  assert.match(stream, /EventSource\.CLOSED/)

  for (const rel of [
    'App.tsx',
    'components/RenderPanel.tsx',
    'components/SubWindowApp.tsx',
    'components/HandoffPanel.tsx',
    'components/TrackList.tsx',
    'components/TransportBar.tsx',
    'components/MixerPanel.tsx',
  ]) {
    assert.doesNotMatch(read(rel), /new EventSource\('\/api\/events'\)/, `${rel} should not construct raw EventSource`)
  }

  assert.match(read('components/TransportBar.tsx'), /trimAudioBuffer\(decoder, captured, latencyCompMsRef\.current \/ 1000\)/)
  assert.match(read('components/FlashScorePanel.tsx'), /setRetakeAbcPrefix\(''\)/)
  assert.match(read('components/daw/DawSelect.tsx'), /const maxHeight = Math\.max\(36, Math\.min\(260, Math\.floor\(available\)\)\)/)
  assert.match(read('components/daw/DawSelect.tsx'), /maxHeight: menuPos\.maxHeight/)
  assert.match(read('components/daw/ContextMenu.tsx'), /useLayoutEffect\(\(\) => \{/)
  assert.match(read('components/daw/ContextMenu.tsx'), /\}, \[props\.x, props\.y, props\.items\]\)/)
  assert.match(read('styles/primitives.css'), /max-width: calc\(100vw - 16px\);/)
  assert.match(read('styles/primitives.css'), /max-height: calc\(100vh - 16px\);/)
  assert.match(read('components/daw/DraftNumberInput.tsx'), /baselineRef\.current = value/)
  assert.match(read('components/daw/DraftNumberInput.tsx'), /if \(committedDuringFocusRef\.current && baselineRef\.current !== null\)/)
})

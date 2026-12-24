import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const frontendDir = fileURLToPath(new URL('..', import.meta.url))
const outDir = mkdtempSync(join(tmpdir(), 'bdf-stage-a2-utils-'))

execFileSync(
  process.execPath,
  [
    fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
    'src/safeStorage.ts',
    'src/tempo.ts',
    'src/routing.ts',
    'src/chords.ts',
    'src/crossfade.ts',
    'src/desktopBridge.ts',
    'src/renderFingerprint.ts',
    'src/shortcuts.ts',
    '--outDir',
    outDir,
    '--module',
    'commonjs',
    '--target',
    'es2020',
    '--skipLibCheck',
    '--ignoreConfig',
  ],
  { cwd: frontendDir, stdio: 'inherit' },
)

const safeStorage = require(join(outDir, 'safeStorage.js'))
const tempo = require(join(outDir, 'tempo.js'))
const routing = require(join(outDir, 'routing.js'))
const chords = require(join(outDir, 'chords.js'))
const crossfade = require(join(outDir, 'crossfade.js'))
const desktopBridge = require(join(outDir, 'desktopBridge.js'))
const renderFingerprint = require(join(outDir, 'renderFingerprint.js'))
const shortcuts = require(join(outDir, 'shortcuts.js'))

test.after(() => {
  try { rmSync(outDir, { recursive: true, force: true }) } catch {}
})

test('safeStorage survives SecurityError and QuotaExceededError and heals NaN preferences', () => {
  safeStorage.clearSafeStorageMemoryForTests()
  const throwingStorage = {
    getItem() { throw new Error('SecurityError') },
    setItem() { throw new Error('QuotaExceededError') },
    removeItem() { throw new Error('SecurityError') },
  }
  global.window = { localStorage: throwingStorage, sessionStorage: throwingStorage }
  try {
    assert.equal(safeStorage.safeStorageGet('k1'), null)
    assert.equal(safeStorage.safeStorageSet('k1', 'val1'), false)
    assert.equal(safeStorage.safeStorageGet('k1'), 'val1')
    assert.equal(safeStorage.safeStorageSet('bad_num', '{bad-json!!999999'), false)
    assert.equal(safeStorage.safeStorageGetInt('bad_num', 4, 1, 16), 4)
    assert.equal(safeStorage.safeStorageGetFiniteNumber('bad_num', 1.0, 0.8, 1.6), 4 > 1.6 ? 1.6 : 4)
    safeStorage.safeStorageSet('nan_num', 'NaN')
    assert.equal(safeStorage.safeStorageGetFiniteNumber('nan_num', 1.0, 0.8, 1.6), 1.0)
    safeStorage.safeStorageRemove('k1')
    assert.equal(safeStorage.safeStorageGet('k1'), null)
  } finally {
    safeStorage.clearSafeStorageMemoryForTests()
    delete global.window
  }
})

test('tempo guards ppq <= 0 and clamps extreme exponential inversions', () => {
  const badProject = { ppq: 0, bpm: 120, tempo_map: [{ ticks: 0, bpm: 120 }, { ticks: 480, bpm: 360, curve: 'linear' }] }
  assert.equal(Number.isFinite(tempo.ticksToSeconds(badProject, 480)), true)
  assert.equal(Number.isFinite(tempo.secondsToTicks(badProject, 1e9)), true)
})

test('routing latency accounts for chord_track.solo and chords cache key ignores mute/visible/volume', () => {
  const limiter = { id: 'fx1', type: 'master_limiter', active: true, bypassed: false, master_limiter: { gain_db: 0, ceiling_db: -1, attack_ms: 1, release_ms: 100 } }
  const proj = {
    id: 'p1',
    ppq: 480,
    bpm: 120,
    tempo_map: [],
    tracks: [{ id: 't1', name: 'T1', type: 'audio', mute: false, solo: false, effects: [limiter], output_target: 'master', sends: [] }],
    buses: [],
    chord_track: { visible: true, mute: false, solo: true, volume: 0.8, clips: [] },
  }
  const plan = routing.planRoutingLatency(proj, 48000, fxs => (fxs?.length ? 0.005 : 0))
  assert.equal(plan.masterInputLatencySeconds, 0)

  const k1 = chords.chordPlaybackCacheKey({ ppq: 480, bpm: 120, tempo_map: [], chord_track: { visible: true, mute: false, volume: 0.8, clips: [] } }, 48000)
  const k2 = chords.chordPlaybackCacheKey({ ppq: 480, bpm: 120, tempo_map: [], chord_track: { visible: false, mute: true, volume: 0.2, clips: [] } }, 48000)
  assert.equal(k1, k2)
})

test('crossfade outgoing tail returns 0 past clip end and desktopBridge rejects URL spoofing and out-of-order sync', () => {
  const ca = { id: 'a', start_ticks: 0, duration_ticks: 960, disabled: false }
  const cb = { id: 'b', start_ticks: 480, duration_ticks: 960, disabled: false }
  const track = { clips: [ca, cb] }
  assert.equal(crossfade.crossfadeGainAt(track, ca, 961), 0)

  global.window = { location: { search: '?desktop=1&shell=tauri&chrome=frameless' } }
  try {
    assert.equal(desktopBridge.isTauriDesktop(), false)
    assert.equal(desktopBridge.isDesktopWebView(), false)
    assert.equal(desktopBridge.isFramelessDesktopChrome(), false)
  } finally {
    delete global.window
  }

  // Instrument render fingerprint exported and deterministic
  const p = { ppq: 480, bpm: 120, tempo_map: [], time_signature: { numerator: 4, denominator: 4 }, signature_map: [] }
  const instTrack = { id: 't1', midi_clips: [], instrument_backend: 'auto', instrument_name: 'piano', midi_program: 0 }
  const h = renderFingerprint.instrumentRenderInputHash(p, instTrack)
  assert.equal(typeof h, 'string')
  assert.equal(h.length, 16)
  assert.equal(renderFingerprint.instrument_render_input_hash(p, instTrack), h)
})

test('eventStream binds visibilitychange and resync_required and api excludes read-only POSTs from projectMutation', () => {
  const streamSrc = readFileSync(join(frontendDir, 'src/eventStream.ts'), 'utf8')
  assert.match(streamSrc, /visibilitychange/)
  assert.match(streamSrc, /resync_required/)
  assert.match(streamSrc, /subscribeServerReconnect/)

  const apiSrc = readFileSync(join(frontendDir, 'src/api.ts'), 'utf8')
  assert.match(apiSrc, /AbortController/)
  assert.match(apiSrc, /READONLY_PROJECT_POST_RE/)
})

test('i18n strips Layer type prefix in EN, sanitizes tracebacks, and localizes runtime/CSS contracts', () => {
  const i18nSrc = readFileSync(join(frontendDir, 'src/i18n/index.tsx'), 'utf8')
  assert.match(i18nSrc, /'Layer type Backing Vocals': 'Backing Vocals'/)
  assert.match(i18nSrc, /Traceback \(most recent call last\)/)

  const zhIndexSrc = readFileSync(join(frontendDir, 'src/i18n/zhCN/index.ts'), 'utf8')
  assert.match(zhIndexSrc, /No ready DiffSinger ONNX voicebank is installed/)
  assert.match(zhIndexSrc, /Unison preset references missing or deleted voice/)

  const tokensCss = readFileSync(join(frontendDir, 'src/styles/tokens.css'), 'utf8')
  assert.match(tokensCss, /--bdf-accent-strong:/)
  assert.match(tokensCss, /--bdf-audio-accent:/)
  assert.match(tokensCss, /--bdf-edge:/)
  assert.match(tokensCss, /@media \(prefers-reduced-motion: reduce\)/)
  assert.match(tokensCss, /@media \(prefers-contrast: more\)/)
  assert.match(tokensCss, /@media \(forced-colors: active\)/)
  assert.match(tokensCss, /:lang\(zh\)/)

  const v2Css = readFileSync(join(frontendDir, 'src/styles/v2-studio.css'), 'utf8')
  assert.match(v2Css, /\.bdf-top-toast-stack\.drawer-open/)
  assert.match(v2Css, /\.bdf-bottom-toast-stack/)
  assert.doesNotMatch(v2Css, /backdrop-filter:\s*blur\(16px\)/)
  assert.match(v2Css, /\.track-list\.v2-track-rail \.tracks-scroll \{[^}]*overflow-y: auto;/)

  const stylesCss = readFileSync(join(frontendDir, 'src/styles.css'), 'utf8')
  assert.doesNotMatch(stylesCss, /#7c5cff/i)
  assert.equal((stylesCss.match(/@media \(max-width: 1150px\)/g) || []).length, 1)
  const primitivesCss = readFileSync(join(frontendDir, 'src/styles/primitives.css'), 'utf8')
  assert.match(primitivesCss, /\.bdf-modal-backdrop \{[^}]*z-index: 960;/)
  assert.match(stylesCss, /\.error-banner\.global \{[^}]*z-index: 900;/)
})

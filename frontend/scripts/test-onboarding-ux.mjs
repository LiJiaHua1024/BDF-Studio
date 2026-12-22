import assert from 'node:assert/strict'
import { mkdtempSync, symlinkSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-onboarding-ux-'))
symlinkSync(fileURLToPath(new URL('../node_modules', import.meta.url)), join(outDir, 'node_modules'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/vocalGuidePreview.ts',
  'src/hooks/useDismissibleLayer.ts',
  'src/i18n/index.tsx',
  '--jsx', 'react-jsx',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  activeVocalGuideNotes,
  noteHasSingableContent,
  trackHasSingableNotes,
  vocalTrackUsesGuidePreview,
  preferredDefaultVoiceForTrack,
  classifyRenderFailure,
} = require(join(outDir, 'vocalGuidePreview.js'))

const {
  shouldDismissOnTarget,
} = require(join(outDir, 'hooks', 'useDismissibleLayer.js'))

const {
  UI_LOCALE_STORAGE_KEY,
  normalizeLocaleToken,
  resolveInitialLocale,
} = require(join(outDir, 'i18n', 'index.js'))

function makeVocalTrack(overrides = {}) {
  return {
    id: 'track_vocal',
    name: 'Lead Vocal',
    type: 'vocal',
    color: '#7367ff',
    voice_id: '',
    reference_voice_path: null,
    language: 'zh',
    notes: [],
    vocal_clips: [],
    clips: [],
    midi_clips: [],
    automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
    breaths: [],
    mute: false,
    solo: false,
    volume: 0.8,
    pan: 0,
    effects: [],
    ...overrides,
  }
}

test('activeVocalGuideNotes skips disabled vocal_clips and sorts chronologically', () => {
  const track = makeVocalTrack({
    vocal_clips: [
      { id: 'clip_on', start_ticks: 0, duration_ticks: 1920, disabled: false },
      { id: 'clip_off', start_ticks: 1920, duration_ticks: 1920, disabled: true },
    ],
    notes: [
      { id: 'n2', start_ticks: 480, duration_ticks: 480, pitch: 64, lyric: 'a', velocity: 90, clip_id: 'clip_on' },
      { id: 'n3', start_ticks: 2400, duration_ticks: 480, pitch: 67, lyric: 'b', velocity: 90, clip_id: 'clip_off' },
      { id: 'n1', start_ticks: 0, duration_ticks: 480, pitch: 60, lyric: 'c', velocity: 90 },
    ],
  })
  assert.deepEqual(activeVocalGuideNotes(track).map(n => n.id), ['n1', 'n2'])
  assert.equal(vocalTrackUsesGuidePreview(track, 0), true)
  assert.equal(vocalTrackUsesGuidePreview(track, 1), false)
  assert.equal(vocalTrackUsesGuidePreview({ ...track, type: 'midi' }, 0), false)
  assert.equal(trackHasSingableNotes(track), true)
  const blankTrack = makeVocalTrack({
    notes: [
      { id: 'b1', start_ticks: 0, duration_ticks: 480, pitch: 60, lyric: '', velocity: 90 },
      { id: 'b2', start_ticks: 480, duration_ticks: 480, pitch: 62, lyric: '-', velocity: 90 },
    ],
  })
  assert.equal(trackHasSingableNotes(blankTrack), false)
  assert.equal(noteHasSingableContent({ lyric: '', phonemes: [{ symbol: 'la', duration_ms: 200, is_vowel: true }] }), true)
})

test('preferredDefaultVoiceForTrack picks matching bundled premade voice', () => {
  const voices = [
    { id: 'premade-studio-female-en', name: 'Studio Vocal · Female (Clear)', origin: 'premade-open-demo', path: '/female.wav' },
    { id: 'premade-studio-male-en', name: 'Studio Vocal · Male (Warm)', origin: 'premade-open-demo', path: '/male.wav' },
  ]
  assert.equal(preferredDefaultVoiceForTrack({ language: 'en' }, voices)?.id, 'premade-studio-female-en')
  assert.equal(preferredDefaultVoiceForTrack({ language: 'zh' }, voices)?.id, 'premade-studio-female-en')
  assert.equal(
    preferredDefaultVoiceForTrack({ language: 'zh' }, [{ id: 'premade-studio-male-en', name: 'Studio Vocal · Male (Warm)', origin: 'premade-open-demo', path: '/male.wav' }])?.id,
    'premade-studio-male-en',
  )
  assert.equal(preferredDefaultVoiceForTrack({ language: 'zh' }, []), null)
})

test('classifyRenderFailure distinguishes missing engines, ffmpeg, and generic errors', () => {
  assert.equal(
    classifyRenderFailure('SoulX-Singer source is missing at X; run scripts/bootstrap_models.py').actionKind,
    'install_vocal',
  )
  assert.equal(
    classifyRenderFailure('ACE-Step checkpoint missing at external/ACE-Step-1.5/checkpoints').actionKind,
    'install_full',
  )
  assert.equal(
    classifyRenderFailure('ffmpeg binary not found in PATH').actionKind,
    'open_setup',
  )
  assert.equal(
    classifyRenderFailure('vocal render requires at least one note with lyrics or phonemes').kind,
    'blank_vocal_lyrics',
  )
  assert.equal(
    classifyRenderFailure('unexpected CUDA OOM error').actionKind,
    'open_jobs',
  )
  assert.equal(
    classifyRenderFailure(
      String.raw`OSError: [Errno 22] Invalid argument: '\\?\C:\Users\李家华\AppData\Local\BDF Studio\resources\runtime\python\Lib\site-packages\g2pM/digest_cedict.pkl' (in soulx_worker.py)`,
    ).actionKind,
    'open_jobs',
  )
  assert.equal(
    classifyRenderFailure('SoulX runtime exited cleanly=False', { vocalEngineReady: true }).actionKind,
    'open_jobs',
  )
})

test('shouldDismissOnTarget respects container boundaries and DawSelect/modal portals', () => {
  const insideNode = { closest: () => null }
  const portalOption = { closest: selector => (selector === '.bdf-select-menu' ? {} : null) }
  const modalNode = { closest: selector => (selector === '.bdf-modal' ? {} : null) }
  const outsideCanvas = { closest: () => null }

  const container = {
    contains(node) {
      return node === insideNode
    },
  }

  assert.equal(shouldDismissOnTarget(insideNode, [container]), false)
  assert.equal(shouldDismissOnTarget(portalOption, [container]), false)
  assert.equal(shouldDismissOnTarget(modalNode, [container]), false)
  assert.equal(shouldDismissOnTarget(outsideCanvas, [container]), true)
})

test('resolveInitialLocale prioritizes query/storage and auto-detects navigator language', () => {
  assert.equal(normalizeLocaleToken('zh-Hans-CN'), 'zh-CN')
  assert.equal(normalizeLocaleToken('zh-SG'), 'zh-CN')
  assert.equal(normalizeLocaleToken('zh_CN'), 'zh-CN')
  assert.equal(normalizeLocaleToken('en-GB'), 'en')

  const originalWindow = globalThis.window
  const makeWindow = (search, stored, nav) => {
    const store = new Map(stored ? [[UI_LOCALE_STORAGE_KEY, stored]] : [])
    return {
      location: { search },
      localStorage: { getItem: key => store.get(key) ?? null },
      navigator: nav,
    }
  }
  try {
    globalThis.window = makeWindow('', null, { languages: ['zh-Hans-CN', 'en-US'], language: 'en-US' })
    assert.equal(resolveInitialLocale(), 'zh-CN')

    globalThis.window = makeWindow('', null, { languages: ['en-GB', 'zh-CN'], language: 'zh-CN' })
    assert.equal(resolveInitialLocale(), 'en')

    globalThis.window = makeWindow('', 'en', { languages: ['zh-CN'], language: 'zh-CN' })
    assert.equal(resolveInitialLocale(), 'en')

    globalThis.window = makeWindow('?lang=zh-CN', 'en', { languages: ['en-US'], language: 'en-US' })
    assert.equal(resolveInitialLocale(), 'zh-CN')

    globalThis.window = makeWindow('', null, { language: 'fr-FR' })
    assert.equal(resolveInitialLocale(), 'en')
  } finally {
    globalThis.window = originalWindow
  }
})

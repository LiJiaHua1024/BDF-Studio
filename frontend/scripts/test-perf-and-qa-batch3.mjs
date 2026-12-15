import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-perf-qa3-'))
execFileSync(process.execPath, [
  new URL('../node_modules/typescript/bin/tsc', import.meta.url).pathname,
  'src/renderFingerprint.ts',
  'src/shortcuts.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: new URL('..', import.meta.url).pathname, stdio: 'inherit' })

const { vocalRenderInputHash } = require(join(outDir, 'renderFingerprint.js'))
const { matchesShortcut } = require(join(outDir, 'shortcuts.js'))

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

function baseVocalTrack(overrides = {}) {
  return {
    id: 't1',
    name: 'Lead',
    type: 'vocal',
    color: '#00c8ff',
    voice_id: '',
    reference_voice_path: null,
    unison_enabled: false,
    unison_offset_ms: 12,
    unison_spread: 0.5,
    unison_voices: [],
    language: 'zh',
    vocal_engine: 'diffsinger',
    diffsinger_voicebank_id: 'chiaki',
    diffsinger_steps: 20,
    notes: [
      {
        id: 'n1',
        start_ticks: 0,
        duration_ticks: 480,
        pitch: 64,
        lyric: '风',
        velocity: 90,
        phonemes: [],
        pitch_curve: [],
        techniques: [],
      },
    ],
    clips: [],
    vocal_clips: [],
    automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
    breaths: [],
    mute: false,
    solo: false,
    volume: 1,
    pan: 0,
    render_revision: 0,
    ...overrides,
  }
}

test('DiffSinger Draft/Balanced/HQ presets alter render fingerprint and UI exposes segmented presets + zh-CN i18n', () => {
  const project = { id: 'p1', title: 'Test', bpm: 120, ppq: 480, tempo_map: [], tracks: [] }
  const trackHq = baseVocalTrack({ diffsinger_steps: 20 })
  const trackBalanced = baseVocalTrack({ diffsinger_steps: 12 })
  const trackDraft = baseVocalTrack({ diffsinger_steps: 8 })

  const hHq = vocalRenderInputHash(project, trackHq)
  const hBalanced = vocalRenderInputHash(project, trackBalanced)
  const hDraft = vocalRenderInputHash(project, trackDraft)
  assert.notEqual(hDraft, hBalanced)
  assert.notEqual(hBalanced, hHq)
  assert.notEqual(hDraft, hHq)

  const renderPanel = read('../src/components/RenderPanel.tsx')
  assert.match(renderPanel, /className="oa-segmented" role="group" aria-label=\{t\('DiffSinger quality preset'\)\}/)
  assert.match(renderPanel, /id: 'draft', steps: 8, label: t\('Draft \(8\)'\)/)
  assert.match(renderPanel, /id: 'balanced', steps: 12, label: t\('Balanced \(12\)'\)/)
  assert.match(renderPanel, /id: 'hq', steps: 20, label: t\('HQ \(20\)'\)/)

  const typesTs = read('../src/types.ts')
  assert.match(typesTs, /stage_timings_ms\?:\s*Record<string,\s*number>/)

  const zhInspector = read('../src/i18n/zhCN/studioInspector.ts')
  for (const label of ['Render quality preset', 'Draft (8)', 'Balanced (12)', 'HQ (20)', 'Release Flash VRAM']) {
    assert.ok(zhInspector.includes(label), `missing zh-CN i18n key: ${label}`)
  }
})

test('Flash VRAM coordination exposes shutdown API and panel action', () => {
  const apiTs = read('../src/api.ts')
  const flashPanel = read('../src/components/FlashScorePanel.tsx')
  assert.match(apiTs, /flashShutdown:\s*\(\)\s*=>\s*request<.*>\('\/api\/flash\/shutdown'/)
  assert.match(flashPanel, /api\.flashShutdown\(\)/)
  assert.match(flashPanel, /Release Flash VRAM/)
})

test('QA P2-01 and P2-02: Japanese Kanji lyrics pass client guard and ? shortcut isolates .lyric-editor without blocking Shift+?', () => {
  const pianoRoll = read('../src/components/PianoRoll.tsx')
  const appTsx = read('../src/App.tsx')

  assert.match(pianoRoll, /\[\\u3040-\\u30ff\\u3400-\\u4dbf\\u4e00-\\u9fff々ー\]/)
  assert.match(pianoRoll, /e\.key === '\?' \|\| \(e\.shiftKey && e\.key === '\/'\)/)
  assert.match(appTsx, /target\.classList\.contains\('lyric-editor'\) && matchesShortcut\(event, 'help\.shortcuts'\)/)

  const questionEv = { key: '?', shiftKey: true, ctrlKey: false, metaKey: false, altKey: false }
  assert.equal(matchesShortcut(questionEv, 'help.shortcuts'), true)
})

test('QA P2-05: AutomationLane merges enabled vocal_clips points in track view and fingerprint tracks clip automation', () => {
  const laneTsx = read('../src/components/AutomationLane.tsx')
  assert.match(laneTsx, /for \(const vc of sortedClips\)/)
  assert.match(laneTsx, /if \(vc\.disabled\) continue/)
  assert.match(laneTsx, /if \(pt\.ticks >= cStart && pt\.ticks <= cEnd\) byTick\.set\(pt\.ticks, pt\)/)

  const trackNoClipPts = baseVocalTrack({
    vocal_clips: [{ id: 'vc1', name: 'Clip 1', start_ticks: 0, duration_ticks: 960, disabled: false, automation: {} }],
  })
  const trackWithClipPts = baseVocalTrack({
    vocal_clips: [
      {
        id: 'vc1',
        name: 'Clip 1',
        start_ticks: 0,
        duration_ticks: 960,
        disabled: false,
        automation: {
          air: [{ ticks: 0, value: 0.72, curve: 'linear' }, { ticks: 480, value: 0.85, curve: 'linear' }],
        },
      },
    ],
  })
  const trackDisabledClipPts = baseVocalTrack({
    vocal_clips: [
      {
        id: 'vc1',
        name: 'Clip 1',
        start_ticks: 0,
        duration_ticks: 960,
        disabled: true,
        automation: {
          air: [{ ticks: 0, value: 0.72, curve: 'linear' }],
        },
      },
    ],
  })
  const project = { id: 'p1', title: 'Test', bpm: 120, ppq: 480, tempo_map: [], tracks: [] }
  assert.notEqual(vocalRenderInputHash(project, trackWithClipPts), vocalRenderInputHash(project, trackNoClipPts))
  assert.equal(vocalRenderInputHash(project, trackDisabledClipPts), vocalRenderInputHash(project, trackNoClipPts))
})

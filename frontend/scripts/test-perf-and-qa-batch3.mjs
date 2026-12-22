import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-perf-qa3-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/renderFingerprint.ts',
  'src/shortcuts.ts',
  'src/vocalAutomation.ts',
  'src/api.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const { vocalRenderInputHash, vocalClipRenderInputHash } = require(join(outDir, 'renderFingerprint.js'))
const { matchesShortcut } = require(join(outDir, 'shortcuts.js'))
const { vocalAutomationPointsForLane, writeVocalAutomationLanePoints } = require(join(outDir, 'vocalAutomation.js'))
const { bootstrapApiToken, getApiAuthHeaders } = require(join(outDir, 'api.js'))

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
  assert.match(renderPanel, /className="bdf-segmented" role="group" aria-label=\{t\('DiffSinger quality preset'\)\}/)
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

test('QA P1-QA-02 and P2-05: AutomationLane clip+track helpers show 4 nodes including cEnd, prevent stale ghosts, and match fingerprint <= cEnd', () => {
  const laneTsx = read('../src/components/AutomationLane.tsx')
  assert.match(laneTsx, /vocalAutomationPointsForLane\(track, props\.clipId, key\)/)
  assert.match(laneTsx, /writeVocalAutomationLanePoints\(track, props\.clipId, lane,/)

  // Clip mode: 3 interior points in clip.automation + 1 end-boundary point in track.automation
  const clipTrack = baseVocalTrack({
    vocal_clips: [
      {
        id: 'vc1',
        name: 'Clip 1',
        start_ticks: 0,
        duration_ticks: 7680,
        disabled: false,
        automation: {
          air: [
            { ticks: 0, value: 0.1, curve: 'linear' },
            { ticks: 1920, value: 0.55, curve: 'linear' },
            { ticks: 3840, value: 0.9, curve: 'linear' },
          ],
        },
      },
    ],
    automation: {
      pitch_cents: [],
      dynamic: [],
      air: [
        { ticks: 7680, value: 0.2, curve: 'linear' },
        { ticks: 9600, value: 0.88, curve: 'linear' },
      ],
      falsetto: [],
      tension: [],
      energy: [],
      volume: [],
      pan: [],
    },
  })
  const clipPoints = vocalAutomationPointsForLane(clipTrack, 'vc1', 'air')
  assert.deepEqual(
    clipPoints.map(p => [p.ticks, p.value]),
    [[0, 0.1], [1920, 0.55], [3840, 0.9], [7680, 0.2]],
  )

  // Clip-owned point at cEnd takes precedence over track-owned point at cEnd
  clipTrack.vocal_clips[0].automation.air.push({ ticks: 7680, value: 0.65, curve: 'linear' })
  assert.equal(vocalAutomationPointsForLane(clipTrack, 'vc1', 'air').find(p => p.ticks === 7680)?.value, 0.65)

  // Drag/delete of cEnd in clip editor strips stale [cStart, cEnd] track points (zero ghost resurrection)
  const remainingWithoutEnd = [
    { ticks: 0, value: 0.1, curve: 'linear' },
    { ticks: 1920, value: 0.55, curve: 'linear' },
    { ticks: 3840, value: 0.9, curve: 'linear' },
  ]
  writeVocalAutomationLanePoints(clipTrack, 'vc1', 'air', remainingWithoutEnd)
  assert.deepEqual(
    vocalAutomationPointsForLane(clipTrack, 'vc1', 'air').map(p => p.ticks),
    [0, 1920, 3840],
  )
  assert.deepEqual(
    clipTrack.automation.air.map(p => p.ticks),
    [9600],
  )

  // Track mode merges enabled clips, skips disabled clips, and clears enabled clips on track write
  const trackModeSubject = baseVocalTrack({
    vocal_clips: [
      {
        id: 'vc_enabled',
        name: 'Enabled',
        start_ticks: 0,
        duration_ticks: 1920,
        disabled: false,
        automation: { air: [{ ticks: 480, value: 0.77, curve: 'linear' }] },
      },
      {
        id: 'vc_disabled',
        name: 'Disabled',
        start_ticks: 3840,
        duration_ticks: 1920,
        disabled: true,
        automation: { air: [{ ticks: 4320, value: 0.12, curve: 'linear' }] },
      },
    ],
  })
  assert.deepEqual(
    vocalAutomationPointsForLane(trackModeSubject, undefined, 'air').map(p => [p.ticks, p.value]),
    [[480, 0.77]],
  )
  writeVocalAutomationLanePoints(trackModeSubject, undefined, 'air', [{ ticks: 480, value: 0.81, curve: 'linear' }])
  assert.deepEqual(trackModeSubject.automation.air, [{ ticks: 480, value: 0.81, curve: 'linear' }])
  assert.deepEqual(trackModeSubject.vocal_clips[0].automation.air, [])
  assert.deepEqual(trackModeSubject.vocal_clips[1].automation.air, [{ ticks: 4320, value: 0.12, curve: 'linear' }])

  // Dual-side render fingerprint tracks clip-owned point right at cEnd (7680), matching backend <= clip_end
  const trackNoEnd = baseVocalTrack({
    vocal_clips: [{
      id: 'vc1',
      name: 'Clip 1',
      start_ticks: 0,
      duration_ticks: 7680,
      disabled: false,
      automation: { air: [{ ticks: 0, value: 0.1, curve: 'linear' }] },
    }],
  })
  const trackWithClipEnd = baseVocalTrack({
    vocal_clips: [{
      id: 'vc1',
      name: 'Clip 1',
      start_ticks: 0,
      duration_ticks: 7680,
      disabled: false,
      automation: {
        air: [
          { ticks: 0, value: 0.1, curve: 'linear' },
          { ticks: 7680, value: 0.9, curve: 'linear' },
        ],
      },
    }],
  })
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
  assert.notEqual(vocalRenderInputHash(project, trackWithClipEnd), vocalRenderInputHash(project, trackNoEnd))
  assert.notEqual(vocalRenderInputHash(project, trackWithClipPts), vocalRenderInputHash(project, trackNoClipPts))
  assert.equal(vocalRenderInputHash(project, trackDisabledClipPts), vocalRenderInputHash(project, trackNoClipPts))
})

test('FRONTEND-LOGIC-01 and Wave 1 auth/Tauri startup hooks', () => {
  // vocalClipRenderInputHash includes clip-owned points at ticks === end (cEnd) and lets clip win collisions
  const project = { id: 'p1', title: 'Clip End', bpm: 120, ppq: 480, tempo_map: [], tracks: [] }
  const clipA = {
    id: 'vc1',
    name: 'Clip 1',
    start_ticks: 0,
    duration_ticks: 1920,
    disabled: false,
    automation: {
      air: [
        { ticks: 0, value: 0.2, curve: 'linear' },
        { ticks: 1920, value: 0.9, curve: 'linear' },
      ],
    },
  }
  const baseNote = baseVocalTrack().notes[0]
  const trackA = baseVocalTrack({
    notes: [{ ...baseNote, clip_id: 'vc1' }],
    vocal_clips: [clipA],
  })
  const trackB = baseVocalTrack({
    notes: [{ ...baseNote, clip_id: 'vc1' }],
    vocal_clips: [{
      ...clipA,
      automation: {
        air: [
          { ticks: 0, value: 0.2, curve: 'linear' },
          { ticks: 1920, value: 0.4, curve: 'linear' },
        ],
      },
    }],
  })
  const hA = vocalClipRenderInputHash(project, trackA, trackA.vocal_clips[0])
  const hB = vocalClipRenderInputHash(project, trackB, trackB.vocal_clips[0])
  assert.notEqual(hA, null)
  assert.notEqual(hB, null)
  assert.notEqual(hA, hB)

  // App.tsx consumes takeInitialDesktopOpenFile and api.ts propagates stored session token header
  const appTsx = read('../src/App.tsx')
  assert.match(appTsx, /initDesktopSessionToken\(\)/)
  assert.match(appTsx, /takeInitialDesktopOpenFile\(\)/)

  const stored = new Map()
  const replaced = []
  const origWindow = global.window
  const origFetch = global.fetch
  global.window = {
    location: { search: '?token=wave1-test-token&foo=1', pathname: '/', hash: '' },
    sessionStorage: {
      getItem: k => stored.get(k) || null,
      setItem: (k, v) => stored.set(k, v),
    },
    history: {
      replaceState: (_s, _t, url) => replaced.push(url),
    },
  }
  global.fetch = async () => ({ ok: true, json: async () => ({ ok: true }) })
  try {
    assert.equal(bootstrapApiToken(), 'wave1-test-token')
    assert.deepEqual(getApiAuthHeaders(), { 'X-BDF-Studio-Token': 'wave1-test-token' })
    assert.equal(replaced[0], '/?foo=1')
  } finally {
    global.window = origWindow
    global.fetch = origFetch
  }
})

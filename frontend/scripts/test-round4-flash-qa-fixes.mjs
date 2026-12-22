import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const frontendDir = fileURLToPath(new URL('..', import.meta.url))
const outDir = mkdtempSync(join(tmpdir(), 'bdf-round4-fixes-'))

execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/tempo.ts',
  'src/api.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: frontendDir, stdio: 'inherit' })

const { barForTick, beatUnitTicks, ticksForBar } = require(join(outDir, 'tempo.js'))
const { api, importAudioClip, recentLocalProjectMutation } = require(join(outDir, 'api.js'))

test.after(() => {
  rmSync(outDir, { recursive: true, force: true })
})

test('PianoRoll preserves automation on adoptServerNoteMutation, clamps SoulX inline phonemes, and sequences async transactions (H1-1..H1-3)', () => {
  const src = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  const auto = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')

  assert.match(src, /if \(incoming\.automation\) target\.automation = incoming\.automation/)
  assert.match(src, /const anchoredVowelBoundary = !isDiffSingerTrack && \(/)
  assert.match(src, /if \(!isDiffSingerTrack && right\.is_vowel && Math\.abs\(right\.start_ms\) < 0\.75\) return/)
  assert.match(src, /const lower = !isDiffSingerTrack \? \(first\.is_vowel \? 0 : -90\) : -120/)
  assert.match(auto, /const lower = first\.is_vowel && !isDiffSingerTrack \? 0 : !isDiffSingerTrack \? -90 : -120/)
  assert.match(src, /asyncTxSeqRef/)
  assert.match(src, /if \(asyncTxSeqRef\.current === reqSeq\)/)
})

test('SignatureLane, ArrangementView, MixerPanel, and VideoLane interaction, lock, alignment, and save flush fixes (H2-1..H2-6)', () => {
  const sig = readFileSync(join(frontendDir, 'src/components/SignatureLane.tsx'), 'utf-8')
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  const mixer = readFileSync(join(frontendDir, 'src/components/MixerPanel.tsx'), 'utf-8')
  const video = readFileSync(join(frontendDir, 'src/components/VideoLane.tsx'), 'utf-8')

  assert.match(sig, /\.piano-roll-shell:hover/)
  assert.match(sig, /\.automation-panel:hover/)
  assert.match(sig, /\.video-lane:hover/)
  assert.match(sig, /hoveringArrangementBodyRef/)

  assert.match(arr, /setWarpMarkerSelection\(current => \(current && clipEditorTarget && current\.clipId === clipEditorTarget\.clipId \? current : null\)\)/)
  assert.match(arr, /const activeWarpSelection = Boolean\(clipEditorTarget && warpMarkerSelection && warpMarkerSelection\.clipId === clipEditorTarget\.clipId && warpMarkerSelection\.ids\.length\)/)
  assert.match(arr, /const items = operationClips\(menuItem\)\.filter\(item => !frozenTrackIds\.has\(item\.trackId\)\)/)
  assert.match(arr, /if \(track\.frozen\) continue/)
  assert.match(arr, /filter\(item => item\.track\.type === 'vocal' && !item\.track\.frozen\)/)
  assert.match(arr, /filter\(track => types\.includes\(track\.type\) && !track\.frozen\)/)
  assert.match(arr, /if \(x2 - x1 > 4\) \{/)

  assert.match(mixer, /layoutSyncKey\?: string/)
  assert.match(mixer, /mixerHeadroomRef\.current && observer/)
  assert.match(mixer, /props\.layoutSyncKey, Boolean\(props\.project\.video_track\?\.clip\)/)

  assert.match(video, /onFlushSave\?: \(\) => Promise<boolean>/)
  assert.match(video, /if \(props\.onFlushSave && !\(await props\.onFlushSave\(\)\)\) return/)
})

test('Metronome bar-aligned click traversal across odd-denominator signature_map changes (H3-1)', () => {
  const project = {
    bpm: 120,
    ppq: 480,
    time_signature: { numerator: 7, denominator: 8 },
    signature_map: [{ bar: 1, numerator: 4, denominator: 4 }],
    tempo_map: [],
  }
  const bar1Start = ticksForBar(project, 1) // 1680 ticks (7/8)
  assert.equal(bar1Start, 1680)

  const clicks = []
  let nowTicks = 1680
  let bar = Math.max(0, barForTick(project, nowTicks))
  let barStart = ticksForBar(project, bar)
  let nextBarStart = ticksForBar(project, bar + 1)
  const initialUnit = beatUnitTicks(project, barStart)
  let tick = barStart + Math.max(0, Math.floor((nowTicks - barStart) / initialUnit)) * initialUnit
  for (let count = 0; count < 5; count++) {
    const clickTick = tick
    const downbeat = Math.abs(clickTick - barStart) < 0.5
    clicks.push({ clickTick, downbeat })
    tick += beatUnitTicks(project, barStart)
    if (tick >= nextBarStart - 0.5 && nextBarStart > barStart) {
      bar += 1
      barStart = nextBarStart
      nextBarStart = ticksForBar(project, bar + 1)
      tick = barStart
    }
  }
  assert.deepEqual(clicks, [
    { clickTick: 1680, downbeat: true },
    { clickTick: 2160, downbeat: false },
    { clickTick: 2640, downbeat: false },
    { clickTick: 3120, downbeat: false },
    { clickTick: 3600, downbeat: true },
  ])

  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.match(app, /signature_map: project\.signature_map \|\| \[\]/)
  assert.match(app, /const clickBarStart = barStart/)
})

test('App project switch lifecycle, save guards, SSE base merge, SubWindow freeze lock, and api mutation tracking (H3-2..H3-5)', async () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  const sub = readFileSync(join(frontendDir, 'src/components/SubWindowApp.tsx'), 'utf-8')

  assert.match(app, /const activeProjectEpochRef = useRef\(0\)/)
  assert.match(app, /const stopPlaybackForProjectSwitch = useCallback\(/)
  assert.match(app, /const isSameActiveProject = \(\) => activeProjectEpochRef\.current === projectEpoch && projectRef\.current\?\.id === next\.id/)
  assert.match(app, /const previousServerBase = serverBaseProjectRef\.current/)
  assert.match(app, /mergeCrossWindowProjects\(previousServerBase, transactionBase\.current, incoming\)/)
  assert.match(app, /layoutSyncKey=/)
  assert.match(app, /onFlushSave=\{flushPendingSave\}/)

  assert.match(sub, /frozenTrackLockViolation/)
  assert.match(sub, /if \(frozenViolation\)/)

  // Verify runtime importAudioClip + desktop import routes mark recentLocalProjectMutation
  const originalFetch = globalThis.fetch
  const seenRecentDuringCall = []
  globalThis.fetch = async url => {
    seenRecentDuringCall.push({ url: String(url), inFlight: api.hasInFlightLocalProjectMutation(), recent: recentLocalProjectMutation() })
    return new Response(JSON.stringify({ project: { id: 'p1' }, track: { id: 't1' }, clip: { id: 'c1' } }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  try {
    await importAudioClip('p1', new Blob(['wav']), 0)
    await api.importDesktopAudioClip({ project_id: 'p1', path: '/tmp/a.wav', start_ticks: 0 })
    assert.equal(seenRecentDuringCall.length, 2)
    assert.equal(seenRecentDuringCall[0].inFlight, true)
    assert.equal(seenRecentDuringCall[0].recent, true)
    assert.equal(seenRecentDuringCall[1].inFlight, true)
    assert.equal(seenRecentDuringCall[1].recent, true)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('RenderPanel and FlashScorePanel localize variance channel labels and auto placeholder (H4-1..H4-2)', () => {
  const renderPanel = readFileSync(join(frontendDir, 'src/components/RenderPanel.tsx'), 'utf-8')
  const flashPanel = readFileSync(join(frontendDir, 'src/components/FlashScorePanel.tsx'), 'utf-8')

  assert.match(renderPanel, /caps\.use_breathiness_embed \? t\('Air'\) : null/)
  assert.match(renderPanel, /caps\.use_tension_embed \? t\('Tension'\) : null/)
  assert.match(renderPanel, /caps\.use_energy_embed \? t\('Energy'\) : null/)
  assert.match(renderPanel, /caps\.use_voicing_embed \? t\('Falsetto'\) : null/)
  assert.match(renderPanel, /caps\.use_key_shift_embed \? t\('Gender'\) : null/)
  assert.match(flashPanel, /: t\('auto'\)/)
})

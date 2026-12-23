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
const srcDir = path.join(frontendDir, 'src')
const require = createRequire(import.meta.url)

const outDir = fs.mkdtempSync(path.join(tmpdir(), 'bdf-studio-w42-fe-'))
execFileSync(process.execPath, [
  path.join(frontendDir, 'node_modules', 'typescript', 'bin', 'tsc'),
  'src/playbackBufferCache.ts',
  'src/crossfade.ts',
  'src/freeze.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: frontendDir, stdio: 'inherit' })

const { PlaybackBufferCache, estimateAudioBufferBytes } = require(path.join(outDir, 'playbackBufferCache.js'))
const { crossfadeIntervals, crossfadeGainFromIntervals, crossfadeGainAt } = require(path.join(outDir, 'crossfade.js'))
const { cloneProjectForUpdate, freezeSourceHash } = require(path.join(outDir, 'freeze.js'))

test.after(() => {
  try { fs.rmSync(outDir, { recursive: true, force: true }) } catch {}
})

test('X-RACE-02: PlaybackBufferCache enforces LRU entry/byte budgets and evicts inactive project buffers', async () => {
  assert.equal(estimateAudioBufferBytes({ length: 1000, numberOfChannels: 2 }), 8000)

  const cache = new PlaybackBufferCache(3, 20_000)
  const makeBuf = (len) => Promise.resolve({ length: len, numberOfChannels: 2 }) // len * 8 bytes

  cache.set('/projA/c1.wav', makeBuf(1000), 8000) // 8000 bytes
  cache.set('/projA/c2.wav', makeBuf(1000), 8000) // 16000 bytes
  await new Promise(r => setTimeout(r, 5))
  assert.equal(cache.size, 2)
  assert.equal(cache.bytes, 16000)

  // Touch c1 so c2 becomes LRU
  assert.ok(cache.get('/projA/c1.wav'))
  cache.set('/projB/c3.wav', makeBuf(1000), 8000) // 24000 > 20000 -> evicts LRU (/projA/c2.wav)
  await new Promise(r => setTimeout(r, 5))
  assert.equal(cache.size, 2)
  assert.equal(cache.get('/projA/c2.wav'), undefined)
  assert.ok(cache.get('/projA/c1.wav'))
  assert.ok(cache.get('/projB/c3.wav'))

  // Project switch retainOnly evicts inactive project URLs immediately
  const evicted = cache.retainOnly(new Set(['/projB/c3.wav']))
  assert.equal(evicted, 1)
  assert.equal(cache.size, 1)
  assert.equal(cache.get('/projA/c1.wav'), undefined)
  assert.ok(cache.get('/projB/c3.wav'))
})

test('fe-arrange-02: crossfadeGainFromIntervals matches crossfadeGainAt without re-sorting per pixel', () => {
  const clipA = { id: 'a', start_ticks: 0, duration_ticks: 960, disabled: false }
  const clipB = { id: 'b', start_ticks: 480, duration_ticks: 960, disabled: false }
  const track = { clips: [clipB, clipA] }

  const intervalsA = crossfadeIntervals(track, clipA)
  assert.equal(intervalsA.length, 1)
  for (const tick of [0, 480, 720, 960]) {
    assert.equal(
      crossfadeGainFromIntervals(intervalsA, tick),
      crossfadeGainAt(track, clipA, tick),
    )
  }

  const arrSrc = fs.readFileSync(path.join(srcDir, 'components/ArrangementView.tsx'), 'utf8')
  assert.match(arrSrc, /const clipCrossfades = crossfadeIntervals\(track, clip\)/)
  assert.match(arrSrc, /crossfadeGainFromIntervals\(clipCrossfades, clip\.start_ticks \+ clipTickPosition\)/)
})

test('fe-arrange-03: cloneProjectForUpdate preserves untouched and live-mixer-only frozen track identities without mutating source', () => {
  const frozenTrack = {
    id: 'tr_frozen',
    name: 'Lead',
    type: 'vocal',
    volume: 0.8,
    pan: 0,
    mute: false,
    solo: false,
    notes: [{ id: 'n1', start_ticks: 0, duration_ticks: 480, pitch: 60, lyric: 'la' }],
    clips: [{ id: 'fc1', path: '/tmp/freeze.wav', start_ticks: 0, duration_ticks: 480 }],
    effects: [],
    automation: { pitch_cents: [], volume: [], pan: [] },
    frozen: { audio_path: '/tmp/freeze.wav', audio_clip_id: 'fc1', sample_rate: 48000, duration_ticks: 480, source_hash: '', context_hash: '' },
  }
  frozenTrack.frozen.source_hash = freezeSourceHash(frozenTrack)
  const unfrozenTrack = {
    id: 'tr_open',
    name: 'Keys',
    type: 'midi',
    volume: 0.7,
    pan: 0,
    mute: false,
    solo: false,
    notes: [],
    clips: [],
    effects: [],
    automation: { volume: [], pan: [] },
    frozen: null,
  }
  const project = {
    id: 'p1',
    bpm: 120,
    ppq: 480,
    room_size: 'studio_8',
    tempo_map: [{ ticks: 0, bpm: 120, curve: 'step' }],
    tracks: [frozenTrack, unfrozenTrack],
  }

  const afterOtherEdit = cloneProjectForUpdate(project, draft => {
    draft.tracks[1].volume = 0.5
  })
  assert.strictEqual(afterOtherEdit.tracks[0], frozenTrack)
  assert.equal(afterOtherEdit.tracks[1].volume, 0.5)
  assert.equal(project.tracks[1].volume, 0.7)

  const afterLiveEdit = cloneProjectForUpdate(project, draft => {
    draft.tracks[0].volume = 0.4
  })
  assert.equal(afterLiveEdit.tracks[0].volume, 0.4)
  assert.equal(frozenTrack.volume, 0.8)
  assert.equal(freezeSourceHash(afterLiveEdit.tracks[0]), frozenTrack.frozen.source_hash)

  const afterIllegalEdit = cloneProjectForUpdate(project, draft => {
    draft.tracks[0].notes[0].pitch = 64
  })
  assert.equal(frozenTrack.notes[0].pitch, 60)
  assert.equal(afterIllegalEdit.tracks[0].notes[0].pitch, 64)
  assert.notEqual(freezeSourceHash(afterIllegalEdit.tracks[0]), frozenTrack.frozen.source_hash)
})

test('DIFF-GAP-FE-01, X-RACE-02, and TAURI-01 open-file listener in App.tsx', () => {
  const appSrc = fs.readFileSync(path.join(srcDir, 'App.tsx'), 'utf8')
  assert.match(appSrc, /if \(flushed\) publishTimelineScroll\(flushed\.scrollTicks\)/)
  assert.match(appSrc, /const decodedPlaybackBuffers = new PlaybackBufferCache\(\)/)
  assert.match(appSrc, /decodedPlaybackBuffers\.retainOnly\(new Set\(urls\)\)/)
  assert.match(appSrc, /window\.addEventListener\('bdf-desktop-open-file', onDesktopOpenFile\)/)
})

test('fe-arrange-01, fe-arrange-04, fe-arrange-05, DIFF-GAP-FE-03, DIFF-GAP-FE-04 in ArrangementView.tsx', () => {
  const arrSrc = fs.readFileSync(path.join(srcDir, 'components/ArrangementView.tsx'), 'utf8')
  assert.match(arrSrc, /systemGenerated: false, sourceId: 'arrangement-edge-scroll'/)
  assert.match(arrSrc, /if \(frozenTrackIds\.size > 0\)/)
  assert.match(arrSrc, /intervals\.some\(interval => vStart < interval\.start && vEnd > interval\.end\)/)
  assert.match(arrSrc, /const nextPhonemes = Array\.isArray\(note\.phonemes\)/)
  assert.match(arrSrc, /function mergeByIdPreservingLocal/)
  assert.match(arrSrc, /trackPayloadFingerprint\(target, true\) !== trackPayloadFingerprint\(baseTrack, true\)/)
})

test('FE-EDITOR-01 and FE-EDITOR-02 in AutomationLane.tsx and PianoRoll.tsx', () => {
  const autoSrc = fs.readFileSync(path.join(srcDir, 'components/AutomationLane.tsx'), 'utf8')
  assert.match(autoSrc, /if \(merged\.absolute_pitch === undefined && prev\.absolute_pitch != null\)/)
  assert.match(autoSrc, /const hasAbsAnchor = lane === 'pitch_cents' && pointDrag\.basePoint\.absolute_pitch != null/)

  const prSrc = fs.readFileSync(path.join(srcDir, 'components/PianoRoll.tsx'), 'utf8')
  assert.match(prSrc, /const clipDragBounds = \(\(\) => \{/)
  assert.match(prSrc, /Do not silently delete an active-clip note that landed inside a sibling clip's note \(FE-EDITOR-02\)/)
})

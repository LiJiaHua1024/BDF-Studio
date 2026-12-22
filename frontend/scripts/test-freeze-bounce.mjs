import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-freeze-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/freeze.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  freezeContextHash,
  freezeSourceHash,
  frozenTrackIsFresh,
  frozenTrackLockViolation,
} = require(join(outDir, 'freeze.js'))
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

const automation = () => ({ pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] })
const midiClip = () => ({
  id: 'midiclip_source',
  name: 'Keys clip',
  start_ticks: 0,
  duration_ticks: 960,
  notes: [{ id: 'note_a', start_ticks: 0, duration_ticks: 480, pitch: 69, velocity: 100, articulation: 'smart' }],
  controller_curves: {},
  disabled: false,
  color: null,
  fade_in_ticks: 0,
  fade_out_ticks: 0,
})
const track = () => ({
  id: 'track_keys',
  name: 'Keys',
  type: 'midi',
  color: '#7c5cff',
  voice_id: 'zero-shot-reference',
  reference_voice_path: null,
  unison_enabled: false,
  unison_offset_ms: 12,
  unison_spread: 0.5,
  unison_voices: [],
  openutau_singer: '',
  openutau_phonemizer: '',
  language: 'zh',
  notes: [],
  clips: [{
    id: 'clip_frozen',
    path: '/tmp/freeze-parity.wav',
    start_ticks: 0,
    duration_ticks: 960,
    offset_ticks: 0,
    disabled: false,
    label: 'Frozen — Keys',
    gain_db: 0,
    fade_in_ticks: 0,
    fade_out_ticks: 0,
    transcribed_lyrics: [],
    warp_markers: [],
    processing_history: [],
    analyzed_bpm: null,
    beat_times: [],
    downbeat_times: [],
    color: null,
    warp_active: false,
    warp_mode: 'crisp',
    warp_slide_seconds: 0,
    warp_slide_ticks: null,
    warp_source: null,
  }],
  midi_clips: [midiClip()],
  vocal_clips: [],
  automation: automation(),
  breaths: [],
  mute: false,
  solo: false,
  volume: 0.8,
  pan: 0,
  output_target: 'master',
  sends: [],
  effects: [],
  midi_channel: null,
  midi_program: null,
  midi_input_device_id: null,
  midi_input_device_name: null,
  midi_input_channel: null,
  midi_input_mode: 'monophonic',
  midi_monitor_enabled: true,
  instrument_name: '',
  instrument_backend: '',
  instrument_unison_enabled: false,
  instrument_unison_offset_ms: 12,
  instrument_unison_spread: 0.5,
  instrument_unison_layers: [],
  room_x: 0,
  room_distance: 0,
  created_by_job_id: null,
  render_path: null,
  render_revision: 0,
  render_fingerprint: null,
  vocal_render_mode: null,
  vocal_control_mode: 'auto',
  frozen: {
    audio_path: '/tmp/freeze-parity.wav',
    audio_clip_id: 'clip_frozen',
    sample_rate: 48000,
    duration_ticks: 960,
    source_hash: '',
    context_hash: '',
    frozen_at: 1,
  },
})
const project = (trackValue) => ({
  id: 'project_test', title: 'Freeze', ppq: 480, bpm: 120, tempo_map: [], room_size: 'studio_8', tracks: [trackValue], buses: [], master_effects: [], metadata: {},
})

test('frontend freeze context hash matches backend canonical hash', () => {
  assert.equal(freezeContextHash(project(track())), 'b09c3d3aba0ff24c')
})

test('frontend freeze context hash matches curved tempo-map backend canonical hash', () => {
  const value = project(track())
  value.bpm = 117.5
  value.room_size = 'choir_16'
  value.tempo_map = [
    { ticks: 0, bpm: 120, curve: 'step', curve_mid_bpm: null },
    { ticks: 960, bpm: 150, curve: 'linear', curve_mid_bpm: 200 },
    { ticks: 1920, bpm: 90, curve: 'step', curve_mid_bpm: null },
  ]
  assert.equal(freezeContextHash(value), '6c59935e9d6ea834')
})

test('freeze source hash matches backend canonical hash and ignores live mixer fields but detects locked source edits', () => {
  const base = track()
  const lockedHash = freezeSourceHash(base)
  assert.equal(lockedHash, 'c7bc4420ab7bbd60')
  const mixer = track()
  mixer.name = 'Renamed'
  mixer.volume = 0.2
  mixer.pan = -0.5
  mixer.mute = true
  mixer.output_target = 'bus_a'
  mixer.sends = [{ id: 'send_a', target_bus_id: 'bus_a', level: 0.5 }]
  mixer.automation.volume = [{ ticks: 0, value: 0.4, curve: 'linear' }]
  mixer.render_path = '/tmp/new-render.wav'
  mixer.render_revision = 4
  mixer.midi_clips[0].render_path = '/tmp/nested-should-not-exist.wav'
  assert.equal(freezeSourceHash(mixer), lockedHash)

  const edited = track()
  edited.midi_clips[0].notes[0].pitch = 70
  assert.notEqual(freezeSourceHash(edited), lockedHash)
  const effects = track()
  effects.effects.push({ id: 'fx_a', type: 'studio_reverb', active: true, bypassed: false })
  assert.notEqual(freezeSourceHash(effects), lockedHash)
  const missingCache = track()
  missingCache.clips = []
  assert.notEqual(freezeSourceHash(missingCache), lockedHash)
})

test('freshness and workstation lock violation use the frozen source/context pair', () => {
  const base = track()
  base.frozen.source_hash = freezeSourceHash(base)
  base.frozen.context_hash = freezeContextHash(project(base))
  assert.equal(frozenTrackIsFresh(project(base), base), true)

  const stale = track()
  stale.frozen = { ...base.frozen }
  stale.clips[0].id = 'clip_frozen'
  const staleProject = project(stale)
  staleProject.bpm = 90
  assert.equal(frozenTrackIsFresh(staleProject, stale), false)

  const beforeProject = project(base)
  const after = JSON.parse(JSON.stringify(base))
  after.midi_clips[0].notes[0].velocity = 90
  assert.equal(frozenTrackLockViolation(beforeProject, project(after))?.id, base.id)
  const mixerAfter = JSON.parse(JSON.stringify(base))
  mixerAfter.volume = 0.1
  assert.equal(frozenTrackLockViolation(beforeProject, project(mixerAfter)), null)
})

test('freeze and bounce implementation surfaces are wired without decorative controls', () => {
  const app = read('../src/App.tsx')
  const arrangement = read('../src/components/ArrangementView.tsx')
  const trackList = read('../src/components/TrackList.tsx')
  const api = read('../src/api.ts')
  const i18n = read('../src/i18n/zhCN/tracksMixer.ts') + read('../src/i18n/zhCN/editors.ts')
  assert.match(app, /frozenTrackLockViolation\(current, next\)/)
  assert.match(app, /frozenTrackIsFresh\(targetProject, track\)/)
  assert.match(app, /adoptServerProject\(response\.project, undoBase\)/)
  assert.match(app, /effects: \[\]/)
  assert.match(app, /midi_clips: \[\]/)
  assert.match(arrangement, /frozenActive \? !isFrozenCacheClip : isFrozenCacheClip/)
  assert.match(arrangement, /bounceClipInPlace\(menu, 'replace'\)/)
  assert.match(arrangement, /Inspect frozen source/)
  assert.match(arrangement, /bounceClipInPlace\(menu, 'new_track'\)/)
  assert.match(trackList, /Freeze track/)
  assert.match(trackList, /Unfreeze track/)
  assert.match(trackList, /Bounce track to new audio track/)
  assert.match(api, /freezeTrack:/)
  assert.match(api, /unfreezeTrack:/)
  assert.match(api, /bounceInPlace:/)
  assert.match(i18n, /冻结轨道/)
  assert.match(i18n, /解冻轨道/)
  assert.match(i18n, /原地落轨片段/)
})

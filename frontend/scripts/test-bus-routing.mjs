import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-routing-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/routing.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  MASTER_OUTPUT_TARGET,
  busTopology,
  planRoutingLatency,
  routingEdgeKey,
  routingPatchCreatesCycle,
  validateProjectRouting,
} = require(join(outDir, 'routing.js'))

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const limiter = id => ({ id, type: 'master_limiter', active: true, bypassed: false, master_limiter: { gain_db: 0, ceiling_db: -1, attack_ms: 1, release_ms: 100 } })
const latencyForEffects = effects => (effects || []).filter(effect => effect.type === 'master_limiter' && effect.active && !effect.bypassed).length * 0.005
const track = (id, extra = {}) => ({
  id,
  name: id,
  type: 'audio',
  color: '#ffffff',
  voice_id: '',
  language: 'en',
  notes: [],
  clips: [],
  automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
  breaths: [],
  mute: false,
  solo: false,
  volume: 1,
  pan: 0,
  render_revision: 0,
  output_target: 'master',
  sends: [],
  ...extra,
})
const bus = (id, extra = {}) => ({
  id,
  type: 'bus',
  name: id,
  color: '#3aa98f',
  mute: false,
  volume: 1,
  pan: 0,
  effects: [],
  output_target: 'master',
  sends: [],
  ...extra,
})
const project = (tracks, buses = []) => ({
  id: 'project_test',
  schema_version: 1,
  title: 'Routing',
  ppq: 480,
  bpm: 120,
  time_signature: { numerator: 4, denominator: 4 },
  tracks,
  buses,
  master_effects: [],
  created_at: 0,
  updated_at: 0,
  metadata: {},
})
const send = (target, level = 0.5, id = `send_${target}`) => ({ id, target_bus_id: target, level })

test('routing validation rejects missing targets, duplicates, self targets, and active bus cycles', () => {
  const a = bus('bus_a')
  const b = bus('bus_b')
  const source = track('track_a', { output_target: 'missing' })
  let p = project([source], [a, b])
  assert.ok(validateProjectRouting(p).some(error => error.includes('missing bus')))

  source.output_target = MASTER_OUTPUT_TARGET
  source.sends = [send('bus_a'), send('bus_a', 0.25, 'send_dup')]
  assert.ok(validateProjectRouting(p).some(error => error.includes('duplicate sends')))
  source.sends = [send('bus_a', 0.2, 'send_same'), send('bus_b', 0.2, 'send_same')]
  assert.ok(validateProjectRouting(p).some(error => error.includes('duplicate send id')))
  source.sends = []

  a.output_target = 'bus_a'
  assert.ok(validateProjectRouting(p).some(error => error.includes('itself')))
  a.output_target = 'bus_b'
  b.sends = [send('bus_a', 0)]
  assert.equal(validateProjectRouting(p).length, 0, 'zero-valued inactive send is a parked edge, not a cycle')
  assert.equal(routingPatchCreatesCycle(p, 'bus_a', 'bus_b'), false, 'parked zero sends do not block a presently acyclic direct-output choice')
  b.sends = [send('bus_a', 0.25)]
  assert.ok(validateProjectRouting(p).some(error => error.includes('cycle detected')))
  assert.equal(routingPatchCreatesCycle(p, 'bus_b', 'bus_a'), true)
})

test('bus topology is upstream-to-downstream for nested routing', () => {
  const upstream = bus('bus_upstream', { output_target: 'bus_downstream' })
  const downstream = bus('bus_downstream')
  const p = project([track('track_a', { output_target: 'bus_upstream' })], [downstream, upstream])
  assert.deepEqual(busTopology(p).map(item => item.id), ['bus_upstream', 'bus_downstream'])
})

test('flat limiter compensation delays lower-latency direct edges to the master input', () => {
  const limited = track('track_limited', { effects: [limiter('fx_limited')] })
  const clean = track('track_clean')
  const plan = planRoutingLatency(project([limited, clean], []), 48000, latencyForEffects, ['bdf-studio-chord-track'])
  assert.equal(plan.masterInputLatencySeconds, 0.005)
  assert.equal(plan.edges[routingEdgeKey('track_limited', 'master', 'direct')].delaySeconds, 0)
  assert.equal(plan.edges[routingEdgeKey('track_clean', 'master', 'direct')].delaySeconds, 0.005)
  assert.equal(plan.edges[routingEdgeKey('bdf-studio-chord-track', 'master', 'direct')].delaySeconds, 0.005)
})

test('nested bus latency accumulates and direct parallel paths are aligned', () => {
  const source = track('track_source', { output_target: 'bus_one' })
  const other = track('track_other')
  const one = bus('bus_one', { effects: [limiter('fx_one')], output_target: 'bus_two' })
  const two = bus('bus_two', { effects: [limiter('fx_two')] })
  const plan = planRoutingLatency(project([source, other], [one, two]), 48000, latencyForEffects)
  assert.equal(plan.busInputLatencySeconds.bus_one, 0)
  assert.equal(plan.busOutputLatencySeconds.bus_one, 0.005)
  assert.equal(plan.busInputLatencySeconds.bus_two, 0.005)
  assert.equal(plan.busOutputLatencySeconds.bus_two, 0.01)
  assert.equal(plan.masterInputLatencySeconds, 0.01)
  assert.equal(plan.edges[routingEdgeKey('track_other', 'master', 'direct')].delaySeconds, 0.01)
  assert.equal(plan.edges[routingEdgeKey('track_source', 'bus_one', 'direct')].delaySeconds, 0)
  assert.equal(plan.edges[routingEdgeKey('bus_one', 'bus_two', 'direct')].delaySeconds, 0)
})

test('parallel send/direct copies and recombining buses are edge-aligned at each summing node', () => {
  const source = track('track_source', { sends: [send('bus_wet', 0.7, 'send_wet')] })
  const wet = bus('bus_wet', { effects: [limiter('fx_wet')], output_target: 'bus_sum' })
  const dryBus = bus('bus_dry', { output_target: 'bus_sum' })
  const sum = bus('bus_sum')
  source.sends.push(send('bus_dry', 1, 'send_dry'))
  const plan = planRoutingLatency(project([source], [wet, dryBus, sum]), 48000, latencyForEffects)
  assert.equal(plan.busInputLatencySeconds.bus_sum, 0.005)
  assert.equal(plan.edges[routingEdgeKey('track_source', 'bus_dry', 'send', 'send_dry')].delaySeconds, 0)
  assert.equal(plan.edges[routingEdgeKey('bus_dry', 'bus_sum', 'direct')].delaySeconds, 0.005)
  assert.equal(plan.edges[routingEdgeKey('bus_wet', 'bus_sum', 'direct')].delaySeconds, 0)
  assert.equal(plan.edges[routingEdgeKey('track_source', 'master', 'direct')].delaySeconds, 0.005)
})

test('latency planning ignores silent source edges and muted downstream buses', () => {
  const clean = track('track_clean')
  const mutedLimited = track('track_muted_limited', { mute: true, effects: [limiter('fx_muted')] })
  let plan = planRoutingLatency(project([mutedLimited, clean], []), 48000, latencyForEffects)
  assert.equal(plan.masterInputLatencySeconds, 0)
  assert.equal(plan.edges[routingEdgeKey('track_clean', 'master', 'direct')].delaySeconds, 0)
  assert.equal(plan.edges[routingEdgeKey('track_muted_limited', 'master', 'direct')], undefined)

  // The playback caller can additionally exclude tracks that have no decoded/
  // synthesized source in the current graph, even when they are not muted.
  const emptyLimited = track('track_empty_limited', { effects: [limiter('fx_empty')] })
  plan = planRoutingLatency(project([emptyLimited, clean], []), 48000, latencyForEffects, [], ['track_clean'])
  assert.equal(plan.masterInputLatencySeconds, 0)
  assert.equal(plan.edges[routingEdgeKey('track_empty_limited', 'master', 'direct')], undefined)

  const source = track('track_source', { output_target: 'bus_muted' })
  const mutedBus = bus('bus_muted', { mute: true, effects: [limiter('fx_muted_bus')] })
  plan = planRoutingLatency(project([source, clean], [mutedBus]), 48000, latencyForEffects)
  assert.equal(plan.masterInputLatencySeconds, 0)
  assert.equal(plan.edges[routingEdgeKey('bus_muted', 'master', 'direct')], undefined)

  const activeBus = bus('bus_active', { effects: [limiter('fx_active_bus')] })
  source.output_target = 'bus_active'
  plan = planRoutingLatency(project([source, clean], [activeBus]), 48000, latencyForEffects)
  assert.equal(plan.masterInputLatencySeconds, 0.005)
  assert.equal(plan.edges[routingEdgeKey('track_clean', 'master', 'direct')].delaySeconds, 0.005)
})

test('playback, snapshot, mixer, and bilingual routing UI are structurally wired', () => {
  const app = read('../src/App.tsx')
  assert.match(app, /planRoutingLatency\(latencyProject, ctx\.sampleRate, effectChainLatencySeconds/)
  assert.match(app, /connectOwnerOutputs\(track, analyser\)/)
  assert.match(app, /connectOwnerOutputs\(bus, graph\.output\)/)
  assert.match(app, /connectDirectMasterZeroSource\('bdf-studio-chord-track', gain\)/)
  assert.match(app, /zeroLatencyDirectMasterSourceIds\.push\('bdf-studio-video-track'\)/)
  assert.match(app, /buses: \(project\.buses \|\| \[\]\)\.map/)
  assert.match(app, /output_target: track\.output_target \|\| 'master'/)
  assert.match(app, /sends: track\.sends \|\| \[\]/)

  const mixer = read('../src/components/MixerPanel.tsx')
  for (const pattern of [
    /function RoutingEditor/,
    /routingPatchCreatesCycle/,
    /mixer-bus-dock/,
    /BusNameEditor/,
    /mixer-bus-name-input/,
    /onPatchBus/,
    /onAddBus/,
    /onDeleteBus/,
    /DawKnob/,
    /output_target: value/,
    /target_bus_id: targetBusId/,
  ]) assert.match(mixer, pattern)
  assert.doesNotMatch(mixer, /candidateSends, true\)/, 'parked zero sends must not pre-block send target choices or later activation checks')

  const subWindow = read('../src/components/SubWindowApp.tsx')
  assert.match(subWindow, /onPatchBus=\{patchBus\}/)
  assert.match(subWindow, /onAddBus=\{addBus\}/)
  assert.match(subWindow, /onDeleteBus=\{deleteBus\}/)
  assert.match(subWindow, /onUndo=\{undoMutation\}/)
  assert.match(subWindow, /onRedo=\{redoMutation\}/)
  assert.match(subWindow, /setPastMutations\(items => \[\.\.\.items\.slice\(-80\), clone\(current\)\]\)/)
  assert.match(subWindow, /getTrackLevel=\{getSyncedTrackLevel\}/)
  assert.match(subWindow, /message\.type === 'mixer_levels'/)
  assert.match(app, /type: 'mixer_levels'/)
  const levelMeter = read('../src/components/LevelMeter.tsx')
  assert.match(levelMeter, /window\.setInterval\(\(\) => paint\(\), 100\)/, 'popup-visible meters need an interval fallback when rAF is throttled')

  const zh = read('../src/i18n/zhCN/tracksMixer.ts')
  for (const text of ['添加总线', '重命名总线', '路由：{title}', '推子后发送电平', '会形成总线环路的目标已禁用']) {
    assert.ok(zh.includes(text), `missing zh-CN routing text: ${text}`)
  }
})

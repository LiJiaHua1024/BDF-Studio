import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-add-layer-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/addLayer.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  ADD_LAYER_TYPES,
  addLayerCandidateCommitted,
  addLayerSelectionValid,
  formatAddLayerSeconds,
  groupAddLayerCandidates,
  layerTypeLabelKey,
  validateAddLayerForm,
} = require(join(outDir, 'addLayer.js'))

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const panel = read('../src/components/AddLayerPanel.tsx')
const app = read('../src/App.tsx')
const dock = read('../src/components/StudioDock.tsx')
const api = read('../src/api.ts')
const zh = read('../src/i18n/zhCN/studioInspector.ts')

const input = (extra = {}) => ({
  layerType: 'drums',
  customInstrument: '',
  caption: 'tight dry drums',
  lyrics: '',
  selectionStart: 1,
  selectionEnd: 2,
  ...extra,
})
const job = (id, extra = {}) => ({
  id,
  project_id: 'project_test',
  mode: 'add_layer',
  status: 'completed',
  progress: 1,
  clip_progress: {},
  created_at: 10,
  candidate_group_id: 'group_a',
  candidate_index: 1,
  ...extra,
})
const projectWithClip = jobId => ({
  tracks: [{ id: 'track_generated', clips: [{ id: 'clip_generated', created_by_job_id: jobId }] }],
})

test('Add a Layer type and selection validation enforce exact bounded contract', () => {
  assert.deepEqual([...ADD_LAYER_TYPES], ['backing_vocals', 'drums', 'bass', 'guitar', 'strings', 'synth', 'custom'])
  assert.equal(layerTypeLabelKey('backing_vocals'), 'Layer type Backing Vocals')
  assert.equal(layerTypeLabelKey('bass'), 'Layer type Bass')
  assert.equal(layerTypeLabelKey('custom'), 'Layer type Custom')

  assert.equal(addLayerSelectionValid(0, 0), false)
  assert.equal(addLayerSelectionValid(2, 1), false)
  assert.equal(addLayerSelectionValid(0, 0.999), false)
  assert.equal(addLayerSelectionValid(0, 1), true)
  assert.equal(addLayerSelectionValid(10, 130), true)
  assert.equal(addLayerSelectionValid(10, 130.001), false)
  assert.equal(addLayerSelectionValid(-0.001, 2), false)
  assert.equal(addLayerSelectionValid(Number.NaN, 2), false)

  assert.match(validateAddLayerForm(input({ selectionStart: 2, selectionEnd: 1 })), /time selection/)
  assert.match(validateAddLayerForm(input({ caption: '  ' })), /style description/)
  assert.match(validateAddLayerForm(input({ caption: 'x'.repeat(513) })), /512/)
  assert.equal(validateAddLayerForm(input()), '')
  assert.equal(validateAddLayerForm(input({ layerType: 'custom' })).length > 0, true)
  assert.equal(validateAddLayerForm(input({ layerType: 'custom', customInstrument: 'glass   harmonica' })), '')
  assert.match(validateAddLayerForm(input({ layerType: 'custom', customInstrument: 'bad\u0001instrument' })), /control/)
  assert.match(validateAddLayerForm(input({ layerType: 'custom', customInstrument: 'bad\u0085instrument' })), /control/)
  assert.match(validateAddLayerForm(input({ layerType: 'custom', customInstrument: 'x'.repeat(121) })), /120/)
  assert.match(validateAddLayerForm(input({ layerType: 'backing_vocals', lyrics: 'x'.repeat(4097) })), /4096/)
  assert.equal(validateAddLayerForm(input({ layerType: 'drums', lyrics: 'hidden retained text' })), '', 'hidden backing-only lyrics are not submitted for instrumental layers')
})

test('selection and candidate time display preserves sub-centisecond truth without noisy fixed precision', () => {
  assert.equal(formatAddLayerSeconds(1), '1.00s')
  assert.equal(formatAddLayerSeconds(1.2), '1.2s')
  assert.equal(formatAddLayerSeconds(1.23456), '1.2346s')
  assert.equal(formatAddLayerSeconds(0.0010416667), '0.001s')
})

test('candidate grouping filters durable Add Layer jobs and commit state follows live project clips', () => {
  const a2 = job('job_a2', { candidate_index: 2, created_at: 11 })
  const a1 = job('job_a1', { candidate_index: 1, created_at: 10 })
  const b1 = job('job_b1', { candidate_group_id: 'group_b', candidate_index: 1, created_at: 12 })
  const foreign = job('job_foreign', { project_id: 'other', created_at: 20 })
  const legacy = job('job_legacy', { mode: 'instrument_layer', created_at: 21 })
  const groups = groupAddLayerCandidates([a2, legacy, b1, a1, foreign], 'project_test')
  assert.deepEqual(groups.map(group => group.groupId), ['group_b', 'group_a'])
  assert.deepEqual(groups[1].jobs.map(item => item.id), ['job_a1', 'job_a2'])

  assert.equal(addLayerCandidateCommitted(a1, projectWithClip('job_a1')), true)
  assert.equal(addLayerCandidateCommitted({ ...a1, add_layer_adopted_clip_id: 'stale_clip' }, { tracks: [] }), false, 'stale adopted ids must not block recommit after undo/delete')
})

test('independent panel form conditional fields actions API and bilingual copy are structurally wired', () => {
  assert.ok(panel.includes('<DawModal open={props.open}'))
  assert.ok(panel.includes("layerType === 'custom'"))
  assert.ok(panel.includes("layerType === 'backing_vocals'"))
  assert.ok(panel.includes('addLayerCandidateCommitted(job, props.project)'))
  assert.ok(panel.includes('job.custom_instrument'), 'custom candidates must expose their truthful instrument metadata')
  assert.ok(panel.includes('props.onAudition(job)'))
  assert.ok(panel.includes('props.onStopAudition()'))
  assert.ok(panel.includes('api.commitAddLayerCandidate(targetProjectId, job.id)'))
  assert.ok(panel.includes('api.cancelJob(job.id)'))
  assert.ok(panel.includes('add-layer-isolated-audio'))
  assert.ok(panel.includes('add-layer-audition-button'))
  assert.ok(panel.includes('add-layer-commit-button'))

  assert.ok(api.includes('/render/add-layer/candidates'))
  assert.ok(api.includes('/render/add-layer/${encodeURIComponent(jobId)}/commit'))
  assert.ok(dock.includes('add-layer-dock-button'))
  assert.ok(dock.includes('onOpenAddLayer'))
  assert.ok(app.includes('<AddLayerPanel'))
  assert.ok(app.includes('addLayerOpen={addLayerPanelOpen}'))
  assert.ok(app.includes('onOpenAddLayer={() => setAddLayerPanelOpen(true)}'))

  for (const key of [
    "'Add a Layer'",
    "'Layer type Backing Vocals'",
    "'Layer type Bass'",
    "'Layer type Custom'",
    "'Audition in place'",
    "'Commit to arrangement'",
    "'Full-song context'",
    "'Selection-only context'",
    "'Candidates stay off the arrangement until you commit one.'",
  ]) assert.ok(zh.includes(key), `missing zh-CN copy for ${key}`)
  assert.equal(panel.includes("t('Bass')"), false, 'instrument Bass must use the context-specific key rather than the music-theory Bass translation')
})

test('in-place audition playback injection is temporary exact master-path and snapshot-aware', () => {
  assert.ok(app.includes("id: 'bdf-studio-add-layer-audition'"))
  assert.ok(app.includes('addLayerAuditionRef.current = value'))
  assert.ok(app.includes('add_layer_audition:'))
  assert.ok(app.includes('arrangement_start_ticks'))
  assert.ok(app.includes('seekTransport(startTicks)'))
  assert.ok(app.includes('void playToggle()'))
  assert.ok(app.includes('setAddLayerAudition(null)'))
  assert.ok(app.includes('clip.created_by_job_id === addLayerAudition.jobId'), 'committing the active candidate must remove its temporary audition source')
  assert.ok(app.includes('`${clip.created_by_job_id}:${clip.id}`'), 'undo integration must distinguish a recreated candidate clip from undo/redo of the original clip')
  assert.ok(app.includes("zeroLatencyDirectMasterSourceIds.push('bdf-studio-add-layer-audition')"))
  assert.ok(app.includes("track.id === 'bdf-studio-add-layer-audition'"))
  assert.ok(app.includes('__bdfStudioAddLayerPlayback'))
  assert.ok(app.includes('projectId: current.id'))
  assert.ok(app.includes('path: job.output_path'))
  assert.ok(app.includes('path: activeAddLayerAudition.path'), 'audition must enter scheduling as a playback source rather than project state')
})

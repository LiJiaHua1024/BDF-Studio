import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-enhancer-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/musicEnhancer.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  enhancerSelectionValid,
  enhancerVersions,
  formatEnhancerSeconds,
  validateEnhancerForm,
  validateKeyOverrideText,
  ENHANCER_STYLE_PRESETS,
} = require(join(outDir, 'musicEnhancer.js'))

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const panel = read('../src/components/MusicEnhancerPanel.tsx')
const abPlayer = read('../src/enhancerAB.ts')
const app = read('../src/App.tsx')
const dock = read('../src/components/StudioDock.tsx')
const api = read('../src/api.ts')
const zh = read('../src/i18n/zhCN/studioInspector.ts')

const input = (extra = {}) => ({
  caption: 'polished pop production',
  lyrics: '',
  consistency: 0.5,
  keyOverride: '',
  selectionStart: 1,
  selectionEnd: 3,
  ...extra,
})
const job = (id, extra = {}) => ({
  id,
  project_id: 'project_test',
  mode: 'music_enhance',
  status: 'completed',
  progress: 1,
  created_at: 10,
  start_s: 1,
  end_s: 3,
  caption: 'polished pop production',
  cover_strength: 0.5,
  enhance_bpm: 120,
  enhance_key: 'C major',
  enhance_key_source: 'detected',
  ...extra,
})
const projectWithClip = jobId => ({
  id: 'project_test',
  tracks: [{ id: 'track_generated', clips: [{ id: 'clip_generated', created_by_job_id: jobId }] }],
})
const emptyProject = { id: 'project_test', tracks: [] }

test('enhancer selection validation enforces finite positive bounded ranges', () => {
  assert.equal(enhancerSelectionValid(1, 3), true)
  assert.equal(enhancerSelectionValid(0, 0.2), true)
  assert.equal(enhancerSelectionValid(-0.5, 3), false)
  assert.equal(enhancerSelectionValid(3, 1), false)
  assert.equal(enhancerSelectionValid(1, 1), false)
  assert.equal(enhancerSelectionValid(Number.NaN, 3), false)
  assert.equal(enhancerSelectionValid(0, 601), false)
  assert.equal(enhancerSelectionValid(0, 600), true)
})

test('enhancer form validation requires style and checks key override', () => {
  assert.equal(validateEnhancerForm(input()), '')
  assert.match(validateEnhancerForm(input({ caption: '  ' })), /target style/)
  assert.match(validateEnhancerForm(input({ selectionEnd: 0 })), /time selection/)
  assert.match(validateEnhancerForm(input({ lyrics: 'x'.repeat(4097) })), /4096/)
  assert.match(validateEnhancerForm(input({ consistency: 1.4 })), /between 0 and 1/)
  assert.match(validateEnhancerForm(input({ keyOverride: 'C' })), /C major or F# minor/)
  assert.equal(validateEnhancerForm(input({ keyOverride: 'F# minor' })), '')
  assert.equal(validateEnhancerForm(input({ keyOverride: 'Bb major' })), '')
  assert.match(validateKeyOverrideText('H major'), /A–G/)
  assert.match(validateKeyOverrideText('C dorian'), /major or minor/)
  assert.equal(validateKeyOverrideText(''), '')
})

test('enhancer versions filter to project music_enhance jobs sorted newest first with commit detection', () => {
  const jobs = [
    job('job_old', { created_at: 5 }),
    job('job_new', { created_at: 30 }),
    job('job_other_project', { project_id: 'other', created_at: 40 }),
    job('job_add_layer', { mode: 'add_layer', created_at: 50 }),
  ]
  const versions = enhancerVersions(jobs, emptyProject)
  assert.deepEqual(versions.map(v => v.job.id), ['job_new', 'job_old'])
  assert.equal(versions[0].committed, false)
  const committedVersions = enhancerVersions(jobs, projectWithClip('job_old'))
  assert.equal(committedVersions.find(v => v.job.id === 'job_old').committed, true)
  assert.equal(committedVersions.find(v => v.job.id === 'job_new').committed, false)
})

test('seconds formatting matches the exact Add a Layer convention', () => {
  assert.equal(formatEnhancerSeconds(1), '1.00s')
  assert.equal(formatEnhancerSeconds(1.2), '1.2s')
  assert.equal(formatEnhancerSeconds(1.23456), '1.2346s')
})

test('style presets only fill editable captions', () => {
  assert.equal(ENHANCER_STYLE_PRESETS.length >= 4, true)
  for (const preset of ENHANCER_STYLE_PRESETS) {
    assert.ok(preset.caption.length > 20)
    assert.ok(preset.key.startsWith('Preset '))
  }
})

test('panel structure wires analysis preview, generation, versions, AB player, and both placements', () => {
  assert.ok(panel.includes('analyzeMusicEnhancement'), 'analysis preview call')
  assert.ok(panel.includes('api.musicEnhance('), 'generation call')
  assert.ok(panel.includes("api.commitEnhancement(targetProjectId, job.id, placement)"), 'commit call')
  assert.ok(panel.includes("'new_track'") && panel.includes("'replace'"), 'both placement modes')
  assert.ok(panel.includes('enhancer-replace-confirm-banner'), 'in-place replace confirmation warning')
  assert.ok(panel.includes('enhancer-place-replace-confirm'), 'explicit replace confirmation button')
  assert.ok(panel.includes('enhancer-place-new-track-primary'), 'non-destructive placement emphasized')
  assert.ok(panel.includes('enhancer-ab-player'), 'AB player markup')
  assert.ok(panel.includes('enhancer-ab-a') && panel.includes('enhancer-ab-b'), 'A/B sides')
  assert.ok(panel.includes('renderFileUrl(job.source_audio)'), 'A side is the exact source mixture')
  assert.ok(panel.includes('renderFileUrl(job.output_path)'), 'B side is the enhanced output')
  assert.ok(panel.includes('DawModal'), 'dismissal-layer modal semantics')
  assert.ok(panel.includes('enhancer-preset-chip'), 'style preset chips')
  assert.ok(!panel.includes('auto_tune'), 'no fake cloud internals')
  assert.ok(panel.includes('abRequestRef.current = job.id'), 'comparison load tagged with its request')
  assert.ok(panel.includes('abRequestRef.current !== job.id'), 'stale comparison loads dispose themselves')
  assert.ok(panel.includes("abRequestRef.current = ''"), 'disposing invalidates in-flight comparison loads')
})

test('AB player schedules both buffers synchronized with clickless crossfade only', () => {
  assert.ok(abPlayer.includes('sourceA.start(startAt, offset)'), 'both sources share one start time')
  assert.ok(abPlayer.includes('sourceB.start(startAt, offset)'), 'both sources share one start time')
  assert.ok(abPlayer.includes('loopEnd = this.loopDuration'), 'identical loop span keeps sync')
  assert.ok(abPlayer.includes('linearRampToValueAtTime'), 'clickless gain ramp switching')
  assert.ok(!abPlayer.includes('setValueAtTime(targetA'), 'switch never hard-clicks gain')
  assert.ok(abPlayer.includes('connect(context.destination)'), 'post-master direct output path documented')
  assert.ok(abPlayer.includes('this.loopDuration = loopDuration'), 'shared minimum duration loop')
})

test('app and dock wire the independent enhancer panel', () => {
  assert.ok(app.includes('MusicEnhancerPanel'), 'panel imported in App')
  assert.ok(app.includes('enhancerPanelOpen'), 'panel state')
  assert.ok(app.includes('onOpenEnhancer'), 'dock open handler')
  assert.ok(app.includes('selection={repaintRange}'), 'panel uses the exact arrangement time selection')
  assert.ok(dock.includes('enhancer-dock-button'), 'dock button')
  assert.ok(api.includes('render/music-enhance/analyze'), 'analysis endpoint')
  assert.ok(api.includes('`/render/music-enhance/${encodeURIComponent(jobId)}/commit`') || api.includes('render/music-enhance/${encodeURIComponent(jobId)}/commit'), 'commit endpoint')
  assert.ok(api.includes('key_override: keyOverride'), 'key override payload')
})

test('zh-CN translations cover the complete enhancer panel copy', () => {
  const required = [
    'Music Enhancer',
    'Enhancement versions',
    'Compare A/B',
    'A · original',
    'B · enhanced',
    'Place as new track',
    'Replace selection',
    'Confirm replace',
    'Destructive in-place replacement removes all contributing notes and clips inside the selection (undoable).',
    'Key override',
    'Consistency with original',
    'Generate enhancement',
    'Target style',
    'Preset polished pop',
    'No enhancement versions yet.',
    'Versions stay off the arrangement until you place one.',
  ]
  for (const key of required) {
    assert.ok(zh.includes(`'${key}'`), `missing zh translation: ${key}`)
  }
})

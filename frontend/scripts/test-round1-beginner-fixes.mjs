import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-round1-fixes-'))

execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/api.ts',
  'src/renderFingerprint.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const { renderFileUrl } = require(join(outDir, 'api.js'))
const { vocalRenderInputHash, vocalRenderPathUsableForPlayback } = require(join(outDir, 'renderFingerprint.js'))

test.after(() => {
  rmSync(outDir, { recursive: true, force: true })
})

test('renderFileUrl resolves last marker and safely URL-encodes path segments', () => {
  assert.equal(renderFileUrl('C:\\renders\\proj_1\\my vocal #1.wav'), '/renders/proj_1/my%20vocal%20%231.wav')
  assert.equal(renderFileUrl('/home/user/renders/work/renders/proj_2/clip.wav'), '/renders/proj_2/clip.wav')
  assert.equal(renderFileUrl('/uploads/歌声.ape'), '/api/uploads/%E6%AD%8C%E5%A3%B0.ape/decoded-audio')
  assert.equal(renderFileUrl(''), null)
})

test('vocalRenderPathUsableForPlayback disables stale/empty renders so live guide or silence plays instead', () => {
  const project = { bpm: 120, ppq: 480, tempo_map: [], signature_map: [] }
  const note = { id: 'n1', start_ticks: 0, duration_ticks: 480, pitch: 60, lyric: '啦', velocity: 90, phonemes: [], pitch_curve: [] }
  const baseTrack = {
    id: 't1',
    type: 'vocal',
    language: 'zh',
    notes: [note],
    automation: { pitch_cents: [] },
    breaths: [],
    vocal_clips: [],
    render_path: 'renders/p1/vocal.wav',
    render_fingerprint: '',
  }
  const freshFp = vocalRenderInputHash(project, baseTrack)
  assert.equal(vocalRenderPathUsableForPlayback(project, { ...baseTrack, render_fingerprint: freshFp }), true)
  // Deleted all notes -> never replay deleted render
  assert.equal(vocalRenderPathUsableForPlayback(project, { ...baseTrack, notes: [], render_fingerprint: freshFp }), false)
  // All clips disabled -> never replay disabled notes' render
  assert.equal(
    vocalRenderPathUsableForPlayback(project, {
      ...baseTrack,
      vocal_clips: [{ id: 'c1', start_ticks: 0, duration_ticks: 960, disabled: true }],
      notes: [{ ...note, clip_id: 'c1' }],
      render_fingerprint: freshFp,
    }),
    false,
  )
  // Edited lyric/pitch after fingerprinted render -> fallback to live guide preview instead of stale old audio
  assert.equal(
    vocalRenderPathUsableForPlayback(project, {
      ...baseTrack,
      notes: [{ ...note, lyric: '天' }],
      render_fingerprint: freshFp,
    }),
    false,
  )
})

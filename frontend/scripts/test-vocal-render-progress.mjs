import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

test('per-clip render progress is typed, published to arrangement, and drawn as passive exact clip overlays', () => {
  const types = read('../src/types.ts')
  assert.match(types, /clip_progress\?: Record<string, number>/)

  const arrangement = read('../src/components/ArrangementView.tsx')
  assert.match(arrangement, /renderJobs\?: RenderJob\[\]/)
  assert.match(arrangement, /activeJob\.clip_progress\?\.\[group\.id\]/)
  assert.match(arrangement, /data-testid="vocal-render-progress"/)
  assert.match(arrangement, /vocal-render-progress-fill/)
  assert.match(arrangement, /completedJob && renderedSource && !waveformReady/)
  assert.match(arrangement, /job\.status === 'running'\) \|\| trackJobs\.find\(job => job\.status === 'queued'/)
  assert.match(arrangement, /latestTerminalJob\?\.status === 'completed'/)

  const css = read('../src/styles.css')
  assert.match(css, /\.vocal-render-progress \{[^}]*pointer-events: none/s)
  assert.match(css, /\.vocal-render-progress-fill/)

  const app = read('../src/App.tsx')
  assert.match(app, /trackJob\.clip_progress\?\.\[activeVocalClip\.id\]/)
  assert.match(app, /data-testid="piano-vocal-render-progress"/)
  assert.match(app, /v2-vocal-status-progress/)
  assert.match(app, /trackJobs\.find\(j => j\.status === 'running'\) \|\| trackJobs\.find\(j => j\.status === 'queued'\)/)
  assert.match(app, /Math\.min\(99, Math\.round\(progressFraction \* 100\)\)/)

  const zh = read('../src/i18n/zhCN/shell.ts')
  for (const text of ['人声渲染进度', '渲染排队中…', 'AI 合成中… {percent}%']) {
    assert.ok(zh.includes(text), `missing zh-CN render progress text: ${text}`)
  }
})

test('rendered vocal waveforms use revisioned cache keys, clip pre-roll trim, and preserve note-thumbnail fallback', () => {
  const arrangement = read('../src/components/ArrangementView.tsx')
  assert.match(arrangement, /function waveformCacheKey\(path: string, revision\?: number, fingerprint\?: string \| null\)/)
  assert.match(arrangement, /clip\.render_revision, clip\.render_fingerprint/)
  assert.match(arrangement, /track\.render_revision, track\.render_fingerprint/)
  assert.match(arrangement, /clip\.render_preroll_seconds/)
  assert.match(arrangement, /ticksToSeconds\(project, Math\.max\(0, startTicks\)\)/)
  assert.match(arrangement, /if \(renderedWaveform && renderedSource\)/)
  assert.match(arrangement, /else if \(groupNotes\.length && !group\.disabled\)/)
  assert.match(arrangement, /group\.disabled \? 'rgba\(91, 97, 111, 0\.30\)'/)
})

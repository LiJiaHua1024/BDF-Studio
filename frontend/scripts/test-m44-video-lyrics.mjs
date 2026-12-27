import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const types = read('../src/types.ts')
const video = read('../src/video.ts')
const monitor = read('../src/components/VideoMonitor.tsx')
const lane = read('../src/components/VideoLane.tsx')
const pictureControls = read('../src/components/VideoPictureControls.tsx')
const renderPanel = read('../src/components/RenderPanel.tsx')
const css = read('../src/styles/inspector-modals.css') + read('../src/styles/v2-studio.css')
const zhShell = read('../src/i18n/zhCN/shell.ts')
const exporter = read('../../bdf_studio/exporters/video.py')

test('video transform schema, monitor preview, lane/monitor controls, and ffmpeg export are wired', () => {
  for (const field of ['scale?: number', 'offset_x?: number', 'offset_y?: number', 'fade_in_ms?: number', 'fade_out_ms?: number']) {
    assert.ok(types.includes(field), field)
  }
  assert.match(video, /videoVisualAlphaAt/)
  assert.match(video, /videoPictureTransform/)
  assert.match(video, /Math\.min\(4/)
  assert.match(video, /beforeEnd \/ fadeOutSeconds/)
  assert.match(video, /visibleDuration/)
  assert.match(monitor, /videoVisualAlphaAt\((?:props\.project|currentProject), timelineSeconds\)/)
  assert.match(monitor, /translate\(\$\{pictureTransform\.x \* 100\}%, \$\{pictureTransform\.y \* 100\}%\)/)
  assert.match(monitor, /scale\(\$\{pictureTransform\.scale\}\)/)
  assert.match(monitor, /video-canvas-preview/)
  assert.match(pictureControls, /Video picture scale/)
  assert.match(pictureControls, /Video picture offset X/)
  assert.match(pictureControls, /Video visual fade in milliseconds/)
  assert.match(pictureControls, /fade_out_ms: Math\.min/)
  assert.match(monitor, /video-picture-transform/)
  assert.match(monitor, /VideoPictureControls/)
  assert.match(exporter, /video_picture_transform_active/)
  assert.match(exporter, /fade=t=in:st=\{source_offset_seconds:\.6f\}/)
  assert.match(exporter, /overlay=x=\(W-w\)\/2/)
  assert.match(exporter, /and not video_picture_transform_active\(clip\)/)
  assert.ok(css.includes('.video-canvas-preview'), 'monitor canvas css')
  assert.ok(css.includes('object-fit: contain'), 'fit-preview css')
  assert.ok(zhShell.includes('视频画面变换控制'), 'zh-CN transform copy')
})

test('export drawer renders the lyric-video (MV) panel', () => {
  assert.match(renderPanel, /import MvPanel from '\.\/MvPanel'/)
  assert.match(renderPanel, /<MvPanel\b/)
})

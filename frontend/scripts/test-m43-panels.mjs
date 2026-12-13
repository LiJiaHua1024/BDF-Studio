import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const renderPanel = read('../src/components/RenderPanel.tsx')
const app = read('../src/App.tsx')
const soundPool = read('../src/components/SoundPool.tsx')
const storyboard = read('../src/components/SpeechStoryboard.tsx')
const arrangement = read('../src/components/ArrangementView.tsx')
const api = read('../src/api.ts')
const zh = read('../src/i18n/zhCN/studioInspector.ts')
const css = read('../src/styles/inspector-modals.css')

test('sound generator loop controls and duration presets are wired', () => {
  assert.match(renderPanel, /soundLoopReady/)
  assert.match(renderPanel, /soundLoopCrossfade/)
  assert.match(renderPanel, /soundDurationPreset/)
  assert.match(renderPanel, /loopReady: soundLoopReady/)
  assert.match(renderPanel, /loopCrossfadeMs:/)
  assert.match(renderPanel, /4 beats/)
  assert.match(renderPanel, /16 beats/)
  assert.match(renderPanel, /bpmAt\(props\.project, soundPositionTicks\)/)
  // truthful prompt-weight absence copy, no placebo control
  assert.match(renderPanel, /Prompt weighting is not offered/)
  assert.ok(zh.includes('不提供提示词权重控制'), 'zh-CN prompt-weight copy')
  assert.ok(zh.includes('无缝循环输出'), 'zh-CN loop copy')
  assert.ok(css.includes('.sound-preset-chip'), 'preset chip css')
  assert.ok(css.includes('.sound-loop-toggle'), 'loop toggle css')
})

test('sound pool component: audition, reuse, rename, delete, drag', () => {
  assert.match(soundPool, /listSoundPool/)
  assert.match(soundPool, /soundPoolAudioUrl/)
  assert.match(soundPool, /placeSoundPoolEntry/)
  assert.match(soundPool, /renameSoundPoolEntry/)
  assert.match(soundPool, /deleteSoundPoolEntry/)
  assert.match(soundPool, /application\/x-openace-soundpool/)
  assert.match(api, /listSoundPool/)
  assert.match(api, /placeSoundPoolEntry/)
  assert.match(arrangement, /application\/x-openace-soundpool/)
  assert.match(arrangement, /placeSoundPoolEntry\(props\.project\.id, soundPoolEntryId, pos\.ticks/)
  assert.ok(zh.includes('音效历史记录池'), 'zh-CN pool copy')
})

test('speech storyboard: rows, per-line audition, parse import, persistence', () => {
  assert.match(storyboard, /speechParse/)
  assert.match(storyboard, /speechPreviewLineUrl/)
  assert.match(storyboard, /speechStoryboardGet/)
  assert.match(storyboard, /speechStoryboardPut/)
  assert.match(storyboard, /props\.refreshToken/)
  assert.match(storyboard, /pause_after_ms/)
  assert.match(storyboard, /single-line re-render/)
  assert.match(renderPanel, /SpeechStoryboard/)
  assert.match(renderPanel, /rows \}\)/, 'generate sends rows')
  assert.match(renderPanel, /refreshToken=\{props\.speechStoryboardSyncVersion \|\| 0\}/)
  assert.match(app, /speech_storyboard/)
  assert.match(app, /setSpeechStoryboardSyncVersion/)
  assert.match(api, /speech_rows/)
  assert.match(api, /speech\/parse/)
  assert.match(api, /speech\/preview-line/)
  assert.match(api, /speech\/storyboard/)
  assert.ok(zh.includes('单句重渲染'), 'zh-CN line re-render copy')
  assert.ok(zh.includes('分镜台本'), 'zh-CN storyboard copy')
  assert.ok(css.includes('.speech-storyboard-row'), 'storyboard css')
})

test('creative library: audio/video save, insert, audition, drag routing', () => {
  assert.match(api, /saveAudioSample/)
  assert.match(api, /saveVideoSample/)
  assert.match(api, /insertAudioSample/)
  assert.match(api, /insertVideoSample/)
  assert.match(api, /sampleMediaUrl/)
  assert.match(renderPanel, /audio:\$\{clip\.id\}/)
  assert.match(renderPanel, /video:lane/)
  assert.match(renderPanel, /application\/x-openace-sample/)
  assert.match(renderPanel, /auditionSample/)
  assert.match(arrangement, /application\/x-openace-sample/)
  assert.match(arrangement, /insertVideoSample\(props\.project\.id, sampleId, pos\.ticks/)
  assert.match(arrangement, /insertAudioSample\(props\.project\.id, sampleId, pos\.ticks/)
  assert.ok(zh.includes('视频轨'), 'zh-CN video lane copy')
  assert.ok(css.includes('.sample-audition-button'), 'audition css')
})

test('no fake-cloud or proprietary parity claims in new copy', () => {
  for (const source of [soundPool, storyboard]) {
    assert.ok(!/SeedAudio quality|ElevenLabs quality|cloud catalog/i.test(source), 'no fake parity claims')
  }
})

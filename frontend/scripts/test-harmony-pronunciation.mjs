import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

test('dictionary pronunciation API and picker wiring are explicit', () => {
  const api = read('../src/api.ts')
  assert.match(api, /\/api\/pronunciation-candidates\?lyric=/)
  assert.match(api, /applyPronunciationOverride/)
  assert.match(api, /resetPronunciationOverride/)
  assert.match(api, /notes\/\$\{noteId\}\/pronunciation/)

  const piano = read('../src/components/PianoRoll.tsx')
  assert.match(piano, /pronunciationSelectionEligible/)
  assert.match(piano, /api\.pronunciationCandidates\(lyric\.trim\(\), language\)/)
  assert.match(piano, /api\.applyPronunciationOverride\(props\.project\.id, props\.track\.id, noteId, candidate\.syllable\)/)
  assert.match(piano, /data-testid="pronunciation-candidates"/)
  assert.match(piano, /disabled=\{!candidate\.renderable\}/)
  assert.match(piano, /matchesShortcut\(event, 'piano\.open-phonemes'\)/)
  assert.match(piano, /target\.notes = incoming\.notes/)
  assert.match(piano, /target\.vocal_clips = incoming\.vocal_clips/)

  const types = read('../src/types.ts')
  assert.match(types, /renderable: boolean/)
})

test('harmony API, dialog payload, undoable app mutation, and bilingual labels are wired', () => {
  const api = read('../src/api.ts')
  assert.match(api, /createHarmony/)
  assert.match(api, /tracks\/\$\{trackId\}\/harmony/)

  const trackList = read('../src/components/TrackList.tsx')
  assert.match(trackList, /Create harmony…/)
  assert.match(trackList, /data-testid="harmony-dialog"/)
  assert.match(trackList, /mode: harmonyMode/)
  assert.match(trackList, /delay_ticks: Math\.max\(0, Math\.min\(240, Math\.round\(harmonyDelayTicks\)\)\)/)
  assert.match(trackList, /volume: Math\.max\(0, Math\.min\(1, harmonyVolume\)\)/)
  assert.match(trackList, /scale_root: harmonyScaleRoot/)
  assert.match(trackList, /scale_type: harmonyScaleType/)
  assert.match(trackList, /Upper third/)
  assert.match(trackList, /Octave down/)

  const app = read('../src/App.tsx')
  assert.match(app, /const createHarmony = useCallback/)
  assert.match(app, /await api\.saveProject\(current\)/)
  assert.match(app, /api\.createHarmony\(current\.id, trackId, options\)/)
  assert.match(app, /setPast\(items => \[\.\.\.items\.slice\(-80\), before\]\)/)
  assert.match(app, /onCreateHarmony=\{createHarmony\}/)

  const zhTracks = read('../src/i18n/zhCN/tracksMixer.ts')
  for (const text of ['智能和声…', '上方三度', '下方五度', '声部延迟 {value} 刻', '备用调性']) {
    assert.ok(zhTracks.includes(text), `missing zh-CN harmony text: ${text}`)
  }
  const zhEditors = read('../src/i18n/zhCN/editors.ts')
  for (const text of ['字典发音直选', '恢复自动音素', '无 token']) {
    assert.ok(zhEditors.includes(text), `missing zh-CN pronunciation text: ${text}`)
  }
})

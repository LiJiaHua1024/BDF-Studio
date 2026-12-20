import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W29-D1-01..06: eventStream reconnect backoff, App save conflict/loop/project_deleted guards, fadeOut NaN & cancelAndHoldAtTime, virtual keyboard Shift & l key', () => {
  const api = read('api.ts')
  assert.match(api, /export function refreshAuthSession\(\): Promise<void>/)

  const stream = read('eventStream.ts')
  assert.match(stream, /MAX_RECONNECT_DELAY_MS = 15000/)
  assert.match(stream, /refreshAuthSession\(\)\.finally\(/)
  assert.match(stream, /source\.addEventListener\('open',/)
  assert.match(stream, /source\.addEventListener\('error',/)
  assert.match(stream, /if \(source\.readyState === EventSource\.CLOSED && refCount > 0\)/)
  assert.match(stream, /clearReconnectTimer\(\)/)

  const app = read('App.tsx')
  assert.match(app, /if \(!options\?\.forceOverwrite && crossWindowConflictRef\.current\?\.projectId === active\.id\)/)
  assert.match(app, /setProjectRef\(clone\(merged\)\)\s*\n\s*applyLoopFromProject\(merged\)/)
  assert.match(app, /setProjectRef\(syncSource\)\s*\n\s*applyLoopFromProject\(syncSource\)/)
  assert.match(app, /pendingSseProjectRef\.current = null/)
  assert.match(app, /nextList = await api\.listProjects\(\)\.catch\(\(\) => list\)/)
  assert.match(app, /Number\.isFinite\(rawVal\) \? rawVal : 1/)
  assert.match(app, /cancelAndHoldAtTime/)
  assert.match(app, /const whiteKeys: Record<string, number> = \{ a: 0, s: 2, d: 4, f: 5, g: 7, h: 9, j: 11, k: 12 \}/)
  assert.match(app, /if \(!virtualKeyboardActive \|\| event\.ctrlKey \|\| event\.metaKey \|\| event\.altKey \|\| event\.shiftKey\) return/)
})

test('W29-D2-01..03: TempoLane batched brush, AutomationLane global offset reset on project switch, PianoRoll no stale drag fallback', () => {
  const tempo = read('components/TempoLane.tsx')
  assert.match(tempo, /writeBrushPoints/)

  const auto = read('components/AutomationLane.tsx')
  assert.match(auto, /\}, \[props\.project\.id,/)

  const piano = read('components/PianoRoll.tsx')
  assert.doesNotMatch(piano, /hadDrag\s*\?\s*.*editorNotes\.find/)
})

test('W29-D3-01..05: ArrangementView MIDI/bounce guards & vocal ripple render invalidation, TrackList & VideoLane project switches', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /async function openMidiClipImport\([^)]*\)/)
  assert.match(arr, /vocalClip\.render_path = null[\s\S]{0,160}vocalClip\.render_fingerprint = null/)
  assert.match(arr, /async function bounceClipInPlace\([^)]*\)/)

  const tracks = read('components/TrackList.tsx')
  assert.match(tracks, /const projectIdRef = useRef\(props\.project\.id\)/)
  assert.match(tracks, /if \(projectIdRef\.current === targetProjectId && doublesSeqRef\.current === seq\) setDoublesBusy\(false\)/)
  assert.match(tracks, /if \(projectIdRef\.current === targetProjectId && harmonySeqRef\.current === seq\) setHarmonyBusy\(false\)/)

  const video = read('components/VideoLane.tsx')
  assert.match(video, /dragRef\.current = null\s*\n\s*gainFocusedRef\.current = false\s*\n\s*setGainDraft\(clip \? String\(clip\.gain_db \|\| 0\) : '0'\)/)
  assert.match(video, /if \(projectRef\.current\.id !== targetProjectId\) return/)
  assert.match(video, /key=\{clip\.id\}/)
})

test('W29-D4-01..07: MusicEnhancer monotonic A/B seq, HandoffPanel busy/project guards, FlashScore stale track clear, RenderPanel guards & hoisted alerts, SpeechStoryboard script reset', () => {
  const enh = read('components/MusicEnhancerPanel.tsx')
  assert.match(enh, /abRequestSeqRef/)
  assert.match(enh, /const activeJobId = abJobRef\.current \|\| abRequestRef\.current/)

  const handoff = read('components/HandoffPanel.tsx')
  assert.match(handoff, /activeProjectIdRef/)
  assert.match(handoff, /setBusy\(settingsPendingRef\.current > 0 \? 'settings' : ''\)/)

  const flash = read('components/FlashScorePanel.tsx')
  assert.match(flash, /setSelectedTrackId\(''\)|setSelectedTrackId\(undefined\)/)

  const render = read('components/RenderPanel.tsx')
  assert.match(render, /activeProjectIdRef/)
  assert.match(render, /setLyricsError\(''\)\s*;\s*return|setLyricsError\(''\)\s*\n\s*return/)

  const speech = read('components/SpeechStoryboard.tsx')
  assert.match(speech, /setScript\(''\)/)
})

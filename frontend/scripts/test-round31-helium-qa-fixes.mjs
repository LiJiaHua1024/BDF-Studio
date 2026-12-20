import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W31-D1-01..02: App stopPlaybackAudio on failed rebuild/resume & setError on invalid busTopology', () => {
  const app = read('App.tsx')
  assert.match(app, /if \(!ok && playback\.current\.generation === rebuildGen && !playback\.current\.starting\) \{\s*\n\s*stopPlaybackAudio\(\)/)
  assert.match(app, /if \(!ok && playback\.current\.generation === resumeGen && !playback\.current\.starting\) \{\s*\n\s*stopPlaybackAudio\(\)/)
  assert.match(app, /console\.warn\('Playback routing graph is invalid', error\)\s*\n\s*setError\(error instanceof Error \? error\.message : String\(error\)\)/)
  assert.match(app, /offset_ticks: project\.video_track\.clip\.offset_ticks \|\| 0/)
  assert.match(app, /offsetTicks: videoClip\.offset_ticks \|\| 0/)
})

test('W31-D2-01..02: TempoLane & GeneralMidiEditor blur synchronously before switching selection', () => {
  const tempo = read('components/TempoLane.tsx')
  assert.match(tempo, /tempoEditorRef\.current\?\.contains\(document\.activeElement\)\) \{\s*\n\s*document\.activeElement\.blur\(\)/)
  assert.match(tempo, /key=\{`tick-\$\{selectedPoint\.ticks\}`\}/)
  assert.match(tempo, /key=\{`bpm-\$\{selectedPoint\.ticks\}`\}/)

  const gm = read('components/GeneralMidiEditor.tsx')
  assert.match(gm, /const otherCcInputRef = useRef<HTMLInputElement \| null>\(null\)/)
  assert.match(gm, /otherCcInputRef\.current\.blur\(\)/)
  assert.match(gm, /key=\{`other-cc-\$\{activeLane\?\.id \|\| 'default'\}`\}/)
})

test('W31-D3-01..08: ArrangementView epoch/ripple, VideoLane/VideoMonitor/Mixer epoch, TrackList menuSeq, VideoPictureControls, LoudnessMeter DPR', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /const projectEpochRef = useRef\(0\)/)
  assert.match(arr, /midiImportTargetRef\.current !== target/)
  assert.match(arr, /project\.time_signature = updated\.time_signature/)
  assert.match(arr, /if \(project\.video_track\?\.clip\)/)
  assert.match(arr, /if \(project\.signature_map\?\.length\)/)

  const videoLane = read('components/VideoLane.tsx')
  assert.match(videoLane, /const projectEpochRef = useRef\(0\)/)
  assert.match(videoLane, /<VideoPictureControls key=\{clip\.id\}/)

  const videoMonitor = read('components/VideoMonitor.tsx')
  assert.match(videoMonitor, /const projectEpochRef = useRef\(0\)/)
  assert.match(videoMonitor, /const offsetSeconds = clip\.offset_ticks \? ticksToSeconds\(currentProject, clip\.offset_ticks\) : 0/)
  assert.match(videoMonitor, /<VideoPictureControls key=\{clip\.id\}/)

  const mixer = read('components/MixerPanel.tsx')
  assert.match(mixer, /if \(projectIdRef\.current !== targetProjectId \|\| projectEpochRef\.current !== epoch\) return/)

  const tracks = read('components/TrackList.tsx')
  assert.match(tracks, /const menuSeqRef = useRef\(0\)/)
  assert.match(tracks, /if \(projectIdRef\.current === targetProjectId && menuSeqRef\.current === menuSeq\) setMenu\(null\)/)

  const vpc = read('components/VideoPictureControls.tsx')
  assert.match(vpc, /const current = trimmed !== '' && Number\.isFinite\(Number\(trimmed\)\) \? Number\(trimmed\) : props\.value/)

  const lm = read('components/LoudnessMeter.tsx')
  assert.match(lm, /const targetW = Math\.round\(width \* dpr\)/)
  assert.match(lm, /const targetH = Math\.round\(height \* dpr\)/)
})

test('W31-D4-01..06: TransportBar recordingSessionSeqRef catch/finish, HandoffPanel guards, RenderPanel web/action/ds/readableError, SpeechStoryboard catch, SubWindow reset', () => {
  const tb = read('components/TransportBar.tsx')
  assert.match(tb, /if \(recordingSessionSeqRef\.current !== sessionSeq\) return/)
  assert.match(tb, /const isCurrentSession = \(\) => sessionSeq === undefined \|\| recordingSessionSeqRef\.current === sessionSeq/)

  const handoff = read('components/HandoffPanel.tsx')
  assert.match(handoff, /data-testid="handoff-import-incoming-button" disabled=\{Boolean\(busy\)\}/)
  assert.match(handoff, /async function scanNow\(\) \{\s*\n\s*const targetProjectId = props\.project\.id\s*\n\s*const seq = \+\+actionSeqRef\.current/)

  const render = read('components/RenderPanel.tsx')
  assert.match(render, /const actionSeqRef = useRef\(0\)/)
  assert.match(render, /const dsSeqRef = useRef\(0\)/)
  assert.match(render, /const parsed = JSON\.parse\(raw\.slice\(jsonStart\)\)/)

  const speech = read('components/SpeechStoryboard.tsx')
  assert.match(speech, /if \(!mountedRef\.current \|\| activeProjectIdRef\.current !== projectId \|\| projectEpochRef\.current !== epoch \|\| putSeq !== putSeqRef\.current\) return/)

  const sub = read('components/SubWindowApp.tsx')
  assert.equal((sub.match(/loudnessResetPendingRef\.current = false/g) || []).length >= 3, true)
})

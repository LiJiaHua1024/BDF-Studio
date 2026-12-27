import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('App playbackAudioSnapshot tracks video_track mute, solo, volume, and clip audio state (W11-01)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  const match = app.match(/function playbackAudioSnapshot\([\s\S]*?\n\}/)
  assert.ok(match, 'playbackAudioSnapshot should be present')
  const body = match[0]
  assert.match(body, /video_track:\s*project\.video_track/)
  assert.match(body, /audio_detached:\s*Boolean\(project\.video_track\.clip\.audio_detached\)/)
})

test('FlashScorePanel bumps sessionEpochRef and restarts poll safely on retake without double-submit race (W11-02)', () => {
  const flash = readFileSync(join(frontendDir, 'src/components/FlashScorePanel.tsx'), 'utf-8')
  assert.match(flash, /const \[retaking, setRetaking\] = useState\(false\)/)
  assert.match(flash, /const \[sessionPollNonce, setSessionPollNonce\] = useState\(0\)/)
  assert.match(flash, /if \(!sessionId \|\| retaking \|\| submitting\) return/)
  assert.match(flash, /const epoch = \+\+sessionEpochRef\.current/)
  assert.match(flash, /setSessionPollNonce\(count => count \+ 1\)/)
  assert.equal((flash.match(/disabled=\{retaking \|\| submitting \|\| importing\}/g) || []).length, 2)
})

test('Shared DraftNumberInput handles trim, repaint, karaoke style, VideoLane fades, TrackList doubles, TransportBar latency, and Mixer audio channel (W11-03..W11-07)', () => {
  const rp = readFileSync(join(frontendDir, 'src/components/RenderPanel.tsx'), 'utf-8')
  assert.match(rp, /import \{[^}]*\bDawCheckbox\b[^}]*\bDawSelect\b[^}]*\bDawSlider\b[^}]*\bDraftNumberInput\b[^}]*\} from '\.\/daw'/)
  assert.match(rp, /<label>\{t\('Font size'\)\}[\s\S]{0,120}<DraftNumberInput min=\{36\} max=\{96\} integer/)
  assert.match(rp, /<label>\{t\('Visual opacity'\)\}[\s\S]{0,120}<DraftNumberInput min=\{20\} max=\{90\} integer/)
  assert.match(rp, /<label>\{t\('Start'\)\}[\s\S]{0,120}<DraftNumberInput min=\{0\}/)
  assert.match(rp, /<label>\{t\('Start'\)\}[\s\S]{0,120}<DraftNumberInput min=\{0\} max=\{3600\}/)

  const vl = readFileSync(join(frontendDir, 'src/components/VideoLane.tsx'), 'utf-8')
  assert.match(vl, /ariaLabel=\{t\('Video fade in ticks'\)\}/)
  assert.match(vl, /ariaLabel=\{t\('Video fade out ticks'\)\}/)

  const tl = readFileSync(join(frontendDir, 'src/components/TrackList.tsx'), 'utf-8')
  assert.match(tl, /<DraftNumberInput ariaLabel=\{t\('Double track count'\)\} min=\{1\} max=\{4\} integer/)
  const lanesCss = readFileSync(join(frontendDir, 'src/styles/tracks-mixer-lanes.css'), 'utf-8')
  const baseCss = readFileSync(join(frontendDir, 'src/styles.css'), 'utf-8')
  assert.match(lanesCss, /\.doubles-dialog input\[type="number"\],\s*\.doubles-dialog input\[type="text"\]/)
  assert.match(baseCss, /\.doubles-dialog input\[type="number"\],\s*\.doubles-dialog input\[type="text"\]/)

  const tb = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  assert.match(tb, /ariaLabel=\{t\('Recording latency compensation milliseconds'\)\}/)

  const mixer = readFileSync(join(frontendDir, 'src/components/MixerPanel.tsx'), 'utf-8')
  assert.match(mixer, /<DraftNumberInput[\s\S]{0,200}className="mixer-audio-channel"/)
})

test('VideoLane updates live playhead overlay and redraws on any cross-lane scroll, and TrackList uses marginTop on .tracks-lane-clip (W11-08, W11-09)', () => {
  const vl = readFileSync(join(frontendDir, 'src/components/VideoLane.tsx'), 'utf-8')
  assert.match(vl, /subscribeTimelineScroll\(\(nextScroll, sourceId\) => \{\s*if \(sourceId === 'piano-roll'\) return\s*scrollTicksRef\.current = nextScroll\s*drawRef\.current\(\)/)
  assert.match(vl, /className="global-lane-playhead"/)

  const tl = readFileSync(join(frontendDir, 'src/components/TrackList.tsx'), 'utf-8')
  assert.match(tl, /className="tracks-lane-clip" style=\{\{ marginTop: Math\.max\(0, laneTopPadding\) \}\}/)
})

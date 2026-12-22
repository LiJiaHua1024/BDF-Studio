import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))

test('App playbackAudioSnapshot tracks midi_clips fades and skips audio/accompaniment track.render_path fallback (W12-01, W12-07)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  const snapMatch = app.match(/function playbackAudioSnapshot\([\s\S]*?\n\}/)
  assert.ok(snapMatch, 'playbackAudioSnapshot should exist')
  const snapBody = snapMatch[0]
  assert.match(snapBody, /midi_clips:[\s\S]*fade_in_ticks:\s*clip\.fade_in_ticks\s*\|\|\s*0/)
  assert.match(snapBody, /midi_clips:[\s\S]*fade_out_ticks:\s*clip\.fade_out_ticks\s*\|\|\s*0/)

  assert.match(
    app,
    /const trackRenderUrls = track\.type !== 'audio' && track\.type !== 'accompaniment' \? \[renderFileUrl\(track\.render_path\)\] : \[\]/,
  )
  assert.match(
    app,
    /else if \(track\.render_path && !clipPaths\.has\(track\.render_path\) && track\.type !== 'audio' && track\.type !== 'accompaniment' && \(track\.type !== 'vocal' \|\| vocalRenderPathUsableForPlayback\(targetProject, track\)\)\)/,
  )
})

test('App attemptRebuild defers during in-flight seek/loopRestart and guards continuous rebuild on active AudioContext (W12-02)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.match(app, /pendingLoopRestart\.current[\s\S]{0,200}loopRestarting\.current[\s\S]{0,200}pendingSeekTicks[\s\S]{0,200}playback\.current\.starting/)
  assert.match(app, /const rebuildPromise = schedulePlayback\(current, ticks, Boolean\(ctx\) && !tempoChanged, 0\.09\)/)
})

test('DraftNumberInput suppresses blur re-commit after Escape cancel or Enter submit (W12-03)', () => {
  const source = readFileSync(join(frontendDir, 'src/components/daw/DraftNumberInput.tsx'), 'utf-8')
  assert.match(source, /const skipNextBlurCommitRef = useRef\(false\)/)
  assert.match(source, /if \(skipNextBlurCommitRef\.current\) \{\s*skipNextBlurCommitRef\.current = false\s*return\s*\}/)
  assert.match(source, /if \(event\.key === 'Escape'\) \{\s*event\.preventDefault\(\)\s*skipNextBlurCommitRef\.current = true[\s\S]{0,320}setDraft\(null\)\s*event\.currentTarget\.blur\(\)/)
  assert.match(source, /else if \(event\.key === 'Enter'\) \{\s*event\.preventDefault\(\)\s*skipNextBlurCommitRef\.current = true\s*commitDraft\(\)\s*event\.currentTarget\.blur\(\)/)
})

test('GeneralMidiEditor hides playhead overlay when scrolled left of KEY_WIDTH (W12-04)', () => {
  const gm = readFileSync(join(frontendDir, 'src/components/GeneralMidiEditor.tsx'), 'utf-8')
  assert.match(gm, /el\.style\.display = px >= KEY_WIDTH \? '' : 'none'\s*el\.style\.transform = `translateX\(\$\{px\}px\)`/)
  assert.match(gm, /const playheadOverlayX = absoluteX\(props\.playheadTicks\)/)
  assert.match(gm, /display: playheadOverlayX >= KEY_WIDTH \? undefined : 'none', transform: `translateX\(\$\{playheadOverlayX\}px\)`/)
})

test('LatencyCalibrationWizard stops late getUserMedia streams idempotently when cancelled while pending (W12-05)', () => {
  const wizard = readFileSync(join(frontendDir, 'src/components/LatencyCalibrationWizard.tsx'), 'utf-8')
  assert.ok(!/if \(cleaned\) return/.test(wizard), 'cleaned single-shot guard must not skip late stream cleanup')
  assert.match(wizard, /await ctx\.audioWorklet\.addModule\('\/latency-capture-worklet\.js'\)\s*if \(!active\(\) \|\| !ctx\) return/)
  assert.match(wizard, /stream = await navigator\.mediaDevices\.getUserMedia\(\{ audio: audioConstraints \}\)\s*if \(!active\(\) \|\| !ctx\) return/)
})

test('ArrangementView allows opening and keeping Audio Clip Editor open for fresh frozen track clips (W12-06)', () => {
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  assert.match(arr, /function canOpenAudioClipEditor\(track: Track \| undefined, clip: AudioClip \| undefined\): boolean/)
  assert.match(arr, /Boolean\(track\.frozen\?\.audio_clip_id\) && track\.frozen\?\.audio_clip_id === clip\.id && frozenTrackIsFresh\(props\.project, track\)/)
  assert.equal((arr.match(/canOpenAudioClipEditor\(track, clip\)/g) || []).length, 3)
})

import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W30-D1-01..02: eventStream scheduleReconnect activeGeneration guard & live MIDI 0xf2 clears songPositionPending', () => {
  const stream = read('eventStream.ts')
  assert.match(stream, /const gen = activeGeneration\s*\n\s*void refreshAuthSession\(\)\.finally\(\(\) => \{\s*\n\s*if \(gen === activeGeneration && refCount > 0\) ensureSharedSource\(\)/)

  const app = read('App.tsx')
  assert.match(app, /if \(clock\.running && clock\.anchorTicks !== null\) \{\s*\n\s*clock\.songPositionPending = false\s*\n\s*seekTransportRef\.current\?\.\(clock\.anchorTicks\)/)
})

test('W30-D3-01..07: AddLayerPanel project/seq guards, ArrangementView focus/MIDI/ripple/bounce, TrackList seqs, VideoLane clip.id focus reset', () => {
  const addLayer = read('components/AddLayerPanel.tsx')
  assert.match(addLayer, /const projectIdRef = useRef\(props\.project\.id\)/)
  assert.match(addLayer, /genSeqRef\.current \+= 1\s*\n\s*commitSeqRef\.current \+= 1\s*\n\s*cancelSeqRef\.current \+= 1/)
  assert.match(addLayer, /setFormError\(''\)\s*\n\s*setGenerating\(false\)\s*\n\s*setCommittingJobId\(''\)\s*\n\s*setCancelingJobId\(''\)/)
  assert.match(addLayer, /if \(projectIdRef\.current !== targetProjectId \|\| genSeqRef\.current !== seq\) return/)

  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /useEffect\(\(\) => \{\s*\n\s*gainInputFocusedRef\.current = false/)
  assert.match(arr, /const bounceSeqRef = useRef\(0\)/)
  assert.match(arr, /midiImportTargetRef = useRef<\{ projectId: string; trackId: string; ticks: number \} \| null>\(null\)/)
  assert.match(arr, /if \(!file \|\| !target \|\| target\.projectId !== projectIdRef\.current\) return/)
  assert.match(arr, /project\.chord_track = updated\.chord_track\s*\n\s*project\.video_track = updated\.video_track\s*\n\s*project\.time_signature = updated\.time_signature\s*\n\s*project\.signature_map = updated\.signature_map/)
  assert.match(arr, /phonemes: nextPhonemes,\s*\n\s*pitch_curve: Array\.isArray\(note\.pitch_curve\)/)
  assert.match(arr, /if \(projectIdRef\.current !== targetProjectId \|\| projectEpochRef\.current !== epoch \|\| bounceSeqRef\.current !== seq\) return/)

  const tracks = read('components/TrackList.tsx')
  assert.match(tracks, /const doublesSeqRef = useRef\(0\)\s*\n\s*const harmonySeqRef = useRef\(0\)/)
  assert.match(tracks, /if \(projectIdRef\.current === targetProjectId && doublesSeqRef\.current === seq\) setDoublesBusy\(false\)/)
  assert.match(tracks, /if \(projectIdRef\.current === targetProjectId && harmonySeqRef\.current === seq\) setHarmonyBusy\(false\)/)

  const video = read('components/VideoLane.tsx')
  assert.match(video, /useEffect\(\(\) => \{\s*\n\s*gainFocusedRef\.current = false\s*\n\s*\}, \[clip\?\.id\]\)/)
})

test('W30-D4-01..05: RenderPanel busy reset & live addClipLyric, HandoffPanel busy reset/seq, FlashScore per-action seqs, TransportBar recordingSessionSeqRef', () => {
  const render = read('components/RenderPanel.tsx')
  assert.match(render, /desktopExportSeqRef\.current \+= 1\s*\n\s*actionSeqRef\.current \+= 1\s*\n\s*dsSeqRef\.current \+= 1\s*\n\s*projectEpochRef\.current \+= 1\s*\n\s*txSeqRef\.current \+= 1\s*\n\s*soundRefUploadSeqRef\.current \+= 1\s*\n\s*sourceUploadSeqRef\.current \+= 1\s*\n\s*referenceUploadSeqRef\.current \+= 1\s*\n\s*setSoundReferenceAudio\(''\)\s*\n\s*setSoundReferenceName\(''\)\s*\n\s*setCoverPreviewUrl\(''\)\s*\n\s*setCoverPreviewError\(''\)\s*\n\s*setBusy\(null\)\s*\n\s*setDsBusy\(null\)\s*\n\s*setPolishNotice\(''\)\s*\n\s*setDsNotice\(''\)\s*\n\s*setDesktopExportBusy\(''\)\s*\n\s*setDesktopExportResult\(null\)/)
  assert.match(render, /if \(!mountedRef\.current \|\| activeProjectIdRef\.current !== targetProjectId \|\| activeTrackIdRef\.current !== targetTrackId\) return/)
  assert.match(render, /const liveTrack = activeProjectRef\.current\.tracks\.find\(item => item\.id === targetTrackId\)/)

  const handoff = read('components/HandoffPanel.tsx')
  assert.match(handoff, /actionSeqRef\.current \+= 1\s*\n\s*settingsSeqRef\.current \+= 1\s*\n\s*setBusy\(''\)\s*\n\s*setError\(''\)\s*\n\s*setNotice\(''\)\s*\n\s*setArtifact\(null\)/)
  assert.match(handoff, /if \(activeProjectIdRef\.current === targetProjectId && actionSeqRef\.current === seq\) setBusy\(''\)/)

  const flash = read('components/FlashScorePanel.tsx')
  assert.match(flash, /const submittingSeqRef = useRef\(0\)\s*\n\s*const retakingSeqRef = useRef\(0\)\s*\n\s*const importingSeqRef = useRef\(0\)/)
  assert.match(flash, /if \(submittingSeqRef\.current === submitSeq\) setSubmitting\(false\)/)
  assert.match(flash, /if \(retakingSeqRef\.current === retakeSeq\) \{\s*\n\s*setRetaking\(false\)/)
  assert.match(flash, /if \(importingSeqRef\.current === importSeq\) setImporting\(false\)/)

  const tb = read('components/TransportBar.tsx')
  assert.match(tb, /const recordingSessionSeqRef = useRef\(0\)/)
  assert.match(tb, /const sessionSeq = \+\+recordingSessionSeqRef\.current/)
  assert.match(tb, /const isCurrent = recordingSessionSeqRef\.current === sessionSeq/)
  assert.match(tb, /const discarded = !isCurrent \|\| recordingDiscardedRef\.current/)
  assert.match(tb, /if \(isCurrent\) recordingDiscardedRef\.current = false/)
})

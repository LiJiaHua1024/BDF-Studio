import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const srcDir = path.resolve(__dirname, '../src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

test('W33-D1: App save/SSE merge guard, inputMonitor resume await, unified VideoClip offset_ticks, vocalAutomation stale clipId guard, videoVisualAlphaAt fade clamp', () => {
  const app = read('App.tsx')
  assert.match(app, /const deferredSse = pendingSseProjectRef\.current/)
  assert.match(app, /const contextRunning = await ensurePlaybackContextRunning\(ctx\)/)
  assert.match(app, /const sourceOffsetSeconds = secondsBetweenTicks\(targetProject, item\.sourceStartTicks - item\.sourceOffsetTicks, item\.sourceStartTicks\) \+ prerollClipped/)

  const va = read('vocalAutomation.ts')
  assert.match(va, /if \(clipId && lane !== 'volume' && lane !== 'pan' && !\(track\.vocal_clips \|\| \[\]\)\.some\(item => item\.id === clipId\)\) \{\s*\n\s*return/)

  const video = read('video.ts')
  assert.match(video, /secondsBetweenTicks\(project, timing\.clip\.start_ticks - timing\.clip\.offset_ticks, timing\.clip\.start_ticks\)/)
  assert.match(video, /const fadeInSeconds = Math\.min\(visibleDuration \/ 2, Math\.max\(0, \(timing\.clip\.fade_in_ms \|\| 0\) \/ 1000\)\)/)
  assert.match(video, /const fadeOutSeconds = Math\.min\(visibleDuration \/ 2, Math\.max\(0, \(timing\.clip\.fade_out_ms \|\| 0\) \/ 1000\)\)/)
})

test('W33-D2: GeneralMidiEditor & PianoRoll scope guards, TempoLane dirty blur early return, AutomationLane active drag guard, SignatureLane dblclick guard', () => {
  const gm = read('components/GeneralMidiEditor.tsx')
  assert.match(gm, /const rootRef = useRef<HTMLDivElement \| null>\(null\)/)
  assert.match(gm, /if \(hoveringOtherPanel && !focusedInside && !editorHoverRef\.current\) return/)
  assert.match(gm, /if \(hoveringNonTimelinePanel && !focusedInside && !editorHoverRef\.current\) return/)
  assert.doesNotMatch(gm, /\(editorHoverRef\.current \|\| !event\.defaultPrevented\)/)
  assert.match(gm, /if \(!dragRef\.current && !controlDragRef\.current && !controlMarqueeRef\.current && !noteMarqueeRef\.current && start &&/)

  const pr = read('components/PianoRoll.tsx')
  assert.match(pr, /const shellRef = useRef<HTMLDivElement \| null>\(null\)/)
  assert.match(pr, /if \(event\.key !== 'Escape'\) \{\s*\n\s*const focusedInside/)
  assert.match(pr, /const bounds = vocalClipAutomationBounds\(props\.track, props\.clipId, 'pitch_cents'\)/)
  assert.match(pr, /if \(event\.button === 2\) \{\s*\n\s*if \(pitchEraseRef\.current\?\.button === 2\)/)

  const tempo = read('components/TempoLane.tsx')
  assert.match(tempo, /const isDirty = Boolean\(/)
  assert.match(tempo, /if \(isDirty\) return/)

  const auto = read('components/AutomationLane.tsx')
  assert.match(auto, /if \(canvasPointerTxRef\.current \|\| selectionDragRef\.current \|\| phonemeDragRef\.current \|\| breathDragRef\.current \|\| automationPointDragRef\.current \|\| dragRef\.current\.drawing\) return/)

  const sig = read('components/SignatureLane.tsx')
  assert.equal((sig.match(/if \(editing && !commitEditing\(\)\) return/g) || []).length >= 2, true)
})

test('W33-D3: VideoMonitor live clip & offset_ticks & prompt guard, ArrangementView flushBeforeServerOp & sampleEnvelopePoint, Mixer saveSelectedChain, VideoLane unmount', () => {
  const vm = read('components/VideoMonitor.tsx')
  assert.match(vm, /const currentClip = currentProject\.video_track\?\.clip/)
  assert.match(vm, /secondsBetweenTicks\(currentProject, currentClip\.start_ticks - currentClip\.offset_ticks, currentClip\.start_ticks\)/)
  assert.match(vm, /setPrompt\(current => \(current\.trim\(\) === submittedPrompt \? '' : current\)\)/)

  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /async function flushBeforeServerOp\(targetProjectId\?: string, expectedEpoch\?: number\): Promise<boolean>/)
  assert.match(arr, /const voiced = left\.voiced === right\.voiced/)

  const mixer = read('components/MixerPanel.tsx')
  assert.match(mixer, /api\.saveFxChain\(name, saveChainDraft\.effects\)[\s\S]{0,200}if \(projectIdRef\.current !== targetProjectId \|\| projectEpochRef\.current !== epoch\) return/)

  const vl = read('components/VideoLane.tsx')
  assert.match(vl, /if \(dragRef\.current\) \{\s*\n\s*dragRef\.current = null\s*\n\s*endTransactionRef\.current\(\)/)
})

test('W33-D4: SoundPool renameSeqRef, SubWindowApp switchSeq placement, RenderPanel projectEpochRef/txSeqRef, FlashScore statusSeqRef & importing, HandoffPanel settingsSeqRef', () => {
  const pool = read('components/SoundPool.tsx')
  assert.match(pool, /const renameSeqRef = useRef\(0\)/)
  assert.match(pool, /className="sound-pool-rename" disabled=\{Boolean\(busyKey\)\}/)

  const sub = read('components/SubWindowApp.tsx')
  assert.match(sub, /if \(message\.type === 'project_switch'\) \{\s*\n\s*const switchSeq = \+\+projectSwitchSeqRef\.current\s*\n\s*if \(projectRef\.current\?\.id !== message\.projectId\)/)

  const rp = read('components/RenderPanel.tsx')
  assert.match(rp, /const projectEpochRef = useRef\(0\)/)
  assert.match(rp, /const txSeqRef = useRef\(0\)/)
  assert.match(rp, /if \(txActive && projectEpochRef\.current === epoch && txSeqRef\.current === txSeq\) props\.endTransaction\?\.\(\)/)

  const flash = read('components/FlashScorePanel.tsx')
  assert.match(flash, /const statusSeqRef = useRef\(0\)/)
  assert.match(flash, /disabled=\{(?:Boolean\(status && !status\.available\) \|\| )?submitting \|\| retaking \|\| importing \|\| sessionStatus === 'queued' \|\| sessionStatus === 'running'\}/)

  const handoff = read('components/HandoffPanel.tsx')
  assert.match(handoff, /const settingsSeqRef = useRef\(0\)/)
  assert.match(handoff, /setBusy\(current => \(current === 'settings' \|\| current === 'directory' \? '' : current\)\)/)
})

import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const frontendDir = fileURLToPath(new URL('..', import.meta.url))
const outDir = mkdtempSync(join(tmpdir(), 'bdf-round2-fixes-'))

execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/api.ts',
  'src/i18n/zhCN/shell.ts',
  'src/i18n/zhCN/editors.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: frontendDir, stdio: 'inherit' })

const { SHELL_ZH_CN } = require(join(outDir, 'i18n/zhCN/shell.js'))
const { EDITORS_ZH_CN } = require(join(outDir, 'i18n/zhCN/editors.js'))

test.after(() => {
  rmSync(outDir, { recursive: true, force: true })
})

test('api.ts uses authedFetch instead of raw fetch across flash/speech/diffsinger binary endpoints', () => {
  const apiSrc = readFileSync(join(frontendDir, 'src/api.ts'), 'utf-8')
  const flashBlock = apiSrc.slice(apiSrc.indexOf('flashSessionPcm:'), apiSrc.indexOf('controlFlashSession:'))
  const speechBlock = apiSrc.slice(apiSrc.indexOf('speechPreviewLineUrl:'), apiSrc.indexOf('speechStoryboardGet:'))
  const dsBlock = apiSrc.slice(apiSrc.indexOf('importDiffSingerArchive:'), apiSrc.indexOf('deleteDiffSingerVoicebank:'))

  for (const [name, block] of [['flashSessionPcm', flashBlock], ['speechPreviewLineUrl', speechBlock], ['importDiffSingerArchive', dsBlock]]) {
    assert.ok(block.includes('authedFetch('), `${name} must call authedFetch(...)`)
    assert.ok(!/\bfetch\(/.test(block), `${name} must not call bare fetch(...)`)
  }
})

test('zh-CN translations cover all 10 runtime conflict, render gate, playback, and tempo toast strings', () => {
  const combined = { ...SHELL_ZH_CN, ...EDITORS_ZH_CN }
  const requiredKeys = [
    'Another window saved conflicting changes. Choose whether to keep your edits or reload the newer version.',
    'Another window saved newer conflicting changes to this project. Choose whether to load the external version or keep your local edits.',
    'Load newer version',
    'Keep my edits & save',
    'Please fix save errors before rendering.',
    'Please save the project before rendering.',
    'Please save the project before predicting pitch.',
    'Unable to play audio: {reason}',
    'Offset pasted tempo points by +{ticks}t to avoid overwriting existing points',
    'A tempo point already exists at tick {tick}; choose a different tick',
  ]
  for (const key of requiredKeys) {
    assert.equal(typeof combined[key], 'string', `Missing zh-CN translation for: ${key}`)
    assert.ok(combined[key].trim().length > 0 && combined[key] !== key, `Untranslated zh-CN entry for: ${key}`)
  }
})

test('TrackList.tsx cloneTrackModel remaps clip IDs before filtering frozen.audio_clip_id and wraps inner track lane', () => {
  const src = readFileSync(join(frontendDir, 'src/components/TrackList.tsx'), 'utf-8')
  assert.ok(src.includes('const copiedFreezeClipId = copy.frozen?.audio_clip_id || null'), 'cloneTrackModel should snapshot frozen audio_clip_id before remapping clip IDs')
  assert.ok(src.includes('.filter(clip => !copiedFreezeClipId || clip.id !== copiedFreezeClipId)'), 'cloneTrackModel should filter frozen cache clip by original id')
  assert.ok(src.includes('vocalClipIdMap'), 'cloneTrackModel should remap vocal_clips and note.clip_id')
  assert.ok(src.includes('className="tracks-lane-clip"'), 'TrackList should wrap .tracks-lane-inner inside .tracks-lane-clip')
})

test('TransportBar.tsx and AutomationLane.tsx fix BPM draft clearing and non-pointer knob/slider transactions', () => {
  const transportSrc = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  assert.ok(transportSrc.includes("const [bpmDraft, setBpmDraft] = useState<string | null>(null)"))
  assert.ok(transportSrc.includes("if (raw.trim() === '')"))
  assert.ok(transportSrc.includes('value={bpmDraft !== null ? bpmDraft : activeBpm}'))

  const autoSrc = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')
  assert.ok(autoSrc.includes('globalPointerTxRef'))
  assert.ok(autoSrc.includes('breathPointerTxRef'))
  assert.ok(autoSrc.includes('globalPointerTxRef.current)'))
  assert.ok(autoSrc.includes('breathPointerTxRef.current)'))
})

test('App.tsx resets saveState on switch, wires audioEditorCloseNonce, preserves monitor chainInput, and guards seek/tempo/setup-nudge', () => {
  const appSrc = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  assert.ok(appSrc.includes('audioEditorCloseNonce'))
  assert.ok(appSrc.includes('chainInput: AudioNode'))
  assert.ok(appSrc.includes('graph.chainInput'))
  assert.ok(appSrc.includes('pendingSeekTicks'))
  assert.ok(appSrc.includes('tempoMapSignature(timingProject) !== tempoMapSignature(current)'))
  assert.ok(appSrc.includes('!firstRunWelcomeOpen'))
  assert.ok(appSrc.includes('above-editor-bar'))
  assert.ok(appSrc.includes('newlyAdoptedSingleClipId'))
  const markCleanStart = appSrc.indexOf('const markCleanServerSnapshot = useCallback')
  const markCleanEnd = appSrc.indexOf('const hasLocalDirtyChanges = useCallback')
  const markCleanBlock = appSrc.slice(markCleanStart, markCleanEnd)
  assert.ok(markCleanBlock.includes("setSaveState('saved')"))
  assert.ok(markCleanBlock.includes("setSaveError('')"))
})

test('Editors, lanes, and responsive CSS include shortcut isolation, scroll sync, unvoiced pitch erase, and 1024px layout guards', () => {
  const tempoSrc = readFileSync(join(frontendDir, 'src/components/TempoLane.tsx'), 'utf-8')
  assert.ok(tempoSrc.includes('useDismissibleLayer'))
  assert.ok(tempoSrc.includes('tempoHoverRef'))
  assert.ok(tempoSrc.includes('stopImmediatePropagation'))

  const videoSrc = readFileSync(join(frontendDir, 'src/components/VideoLane.tsx'), 'utf-8')
  assert.ok(videoSrc.includes('subscribeTimelineScroll'))
  assert.ok(videoSrc.includes('getLiveScrollTicks'))

  const arrSrc = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')
  assert.ok(arrSrc.includes('audioEditorCloseNonce'))
  assert.ok(arrSrc.includes("window.addEventListener('keydown', onKeyDown, true)"))
  assert.ok(arrSrc.includes('hitAudioClipList(track)'))

  const gmSrc = readFileSync(join(frontendDir, 'src/components/GeneralMidiEditor.tsx'), 'utf-8')
  assert.ok(gmSrc.includes('if (event.defaultPrevented || isImeComposing(event) || isShortcutCaptureEvent(event)) return'))
  assert.ok(gmSrc.includes('event.stopImmediatePropagation()'))

  const pianoSrc = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  assert.ok(pianoSrc.includes('if (left.absolute_pitch == null || right.absolute_pitch == null) return null'))
  assert.ok(pianoSrc.includes('absolute_pitch: null'))
  assert.ok(pianoSrc.includes('Math.max(0,'))
  assert.ok(pianoSrc.includes('await props.onFlushSave()'))

  const v2Css = readFileSync(join(frontendDir, 'src/styles/v2-studio.css'), 'utf-8')
  assert.ok(v2Css.includes('.tracks-lane-clip'))
  assert.ok(v2Css.includes('.bdf-setup-nudge.above-editor-bar'))
  assert.ok(v2Css.includes('@media (max-width: 1260px)'))
  assert.ok(v2Css.includes('.workspace-grid.mixer-open .v2-toolbar-right'))
  assert.ok(v2Css.includes('.bdf-studio-dock-right {\n    position: static;'))

  const edCss = readFileSync(join(frontendDir, 'src/styles/editors.css'), 'utf-8')
  assert.ok(edCss.includes('max-height: calc(100% - 12px);'))
})

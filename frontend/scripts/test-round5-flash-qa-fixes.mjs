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
const outDir = mkdtempSync(join(tmpdir(), 'bdf-round5-fixes-'))

execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/tempo.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: frontendDir, stdio: 'inherit' })

const { barForTick, beatUnitTicks, signatureAtTick, ticksForBar } = require(join(outDir, 'tempo.js'))

test.after(() => {
  rmSync(outDir, { recursive: true, force: true })
})

test('Compound 6/8 and 7/8 bar/beat math aligns grids without 480-tick hardcoding (H2-8)', () => {
  const sigProject = {
    ppq: 480,
    bpm: 120,
    tempo_map: [],
    time_signature: { numerator: 6, denominator: 8 },
    signature_map: [{ bar: 1, numerator: 7, denominator: 8 }],
  }
  assert.equal(beatUnitTicks(sigProject, 0), 240)
  assert.equal(ticksForBar(sigProject, 1), 1440)
  assert.equal(barForTick(sigProject, 1440), 1)
  assert.equal(signatureAtTick(sigProject, 1440).numerator, 7)
  assert.equal(ticksForBar(sigProject, 2), 3120)
})

test('PianoRoll, AutomationLane, and GeneralMidiEditor input, sequence, and brush span fixes (H1-1..H1-8)', () => {
  const pr = readFileSync(join(frontendDir, 'src/components/PianoRoll.tsx'), 'utf-8')
  const auto = readFileSync(join(frontendDir, 'src/components/AutomationLane.tsx'), 'utf-8')
  const gm = readFileSync(join(frontendDir, 'src/components/GeneralMidiEditor.tsx'), 'utf-8')

  assert.match(pr, /onPointerCancel=\{onPointerCancel\}/)
  assert.match(pr, /const pasteSeqRef = useRef\(0\)/)
  assert.match(pr, /const syncPhonemeSeqRef = useRef\(0\)/)
  assert.match(pr, /const bakePitchSeqRef = useRef\(0\)/)
  assert.match(pr, /spans: \{ minTick: number; maxTick: number \}\[\]; spanOpen: boolean/)
  assert.match(pr, /stroke\.spanOpen = false/)

  assert.match(auto, /\['ja', 'jp', 'japanese'\]/)
  assert.match(auto, /canvas\.addEventListener\('wheel', listener, \{ passive: false \}\)/)

  assert.match(gm, /!event\.shiftKey && !event\.ctrlKey && !event\.metaKey && !hitNote\(x, y, rect\.height\)\)/)
  assert.match(gm, /const next = current\.filter\(id => visibleIds\.has\(id\) \|\| !knownIds\.has\(id\)\)/)
  assert.match(gm, /const activeSelectedNoteIds = useMemo\(/)
  assert.match(gm, /disabled=\{!activeSelectedNoteIds\.length\}/)
  assert.match(gm, /props\.project\]\)/)
})

test('ChordLane, SignatureLane, TrackList, TempoLane, MixerPanel, and ArrangementView Wave 5 fixes (H2-1..H2-8)', () => {
  const chord = readFileSync(join(frontendDir, 'src/components/ChordLane.tsx'), 'utf-8')
  const sig = readFileSync(join(frontendDir, 'src/components/SignatureLane.tsx'), 'utf-8')
  const tl = readFileSync(join(frontendDir, 'src/components/TrackList.tsx'), 'utf-8')
  const tempo = readFileSync(join(frontendDir, 'src/components/TempoLane.tsx'), 'utf-8')
  const mixer = readFileSync(join(frontendDir, 'src/components/MixerPanel.tsx'), 'utf-8')
  const arr = readFileSync(join(frontendDir, 'src/components/ArrangementView.tsx'), 'utf-8')

  assert.match(chord, /const ordered = sortedChords\(clip\)/)
  assert.match(chord, /if \(chordEndTicks < clip\.duration_ticks - 1 && \(!next \|\| next\.start_ticks > chordEndTicks \+ 1\) && x >= chordEndX && x <= chordEndX \+ 16\)/)
  assert.match(sig, /if \(fixedPasteChord && clipboardRef\.current\)/)
  assert.match(tl, /validBusIds\?: Set<string>/)
  assert.match(tl, /validBusIds\.has\(send\.target_bus_id\)/)
  assert.match(tempo, /const unit = beatUnitTicks\(props\.project, barStart\)/)
  assert.match(mixer, /onFlushSave\?: \(\) => Promise<boolean>/)
  assert.match(mixer, /if \(props\.onFlushSave\)/)

  assert.match(arr, /onProjectAdopted\?\(project: Project, undoBase\?: Project\): void/)
  assert.match(arr, /if \(pos\.y >= arrangementScrollTop && pos\.y < arrangementScrollTop \+ RULER_HEIGHT\) return/)
  assert.match(arr, /ctx\.beginPath\(\); ctx\.rect\(LABEL_WIDTH, clipTop, Math\.max\(0, width - LABEL_WIDTH\), clipH\); ctx\.clip\(\)/)
  assert.match(arr, /const removable = markers\.some\(\(item, index\) => index > 0 && index < markers\.length - 1 && warpMarkerSelection\.ids\.includes\(item\.id\)\)/)
  assert.match(arr, /const activeWarpSelection = Boolean\(clipEditorTarget && warpMarkerSelection && warpMarkerSelection\.clipId === clipEditorTarget\.clipId && warpMarkerSelection\.ids\.length\)/)
  assert.equal((arr.match(/await api\.saveProject\(props\.project\)/g) || []).length, 1)
  assert.match(arr, /async function flushBeforeServerOp/)
})

test('App, TransportBar, and SubWindowApp Wave 5 fixes (H3-1..H3-6, H6-3)', () => {
  const app = readFileSync(join(frontendDir, 'src/App.tsx'), 'utf-8')
  const bar = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  const sub = readFileSync(join(frontendDir, 'src/components/SubWindowApp.tsx'), 'utf-8')

  assert.match(app, /clips: \[frozenClip\]/)
  assert.match(app, /if \(!deferred && !continuous\)/)
  assert.match(app, /const projectTransitionSeqRef = useRef\(0\)/)
  assert.match(app, /if \(midiSessionRef\.current\) \{[\s\S]*midiSessionRef\.current\.active\.clear\(\)/)
  assert.match(app, /if \(deletingActive && locallyDeletingProjectId\.current === targetId\) locallyDeletingProjectId\.current = null/)
  const bridge = readFileSync(join(frontendDir, 'src/desktopBridge.ts'), 'utf-8')
  assert.match(app, /classifyDesktopOpenFileKind\(/)
  assert.match(bridge, /lower\.endsWith\('\.bdfproj'\) \|\| lower\.endsWith\('\.bdf\.json'\)/)
  assert.match(app, /onFlushSave=\{flushPendingSave\}/)
  assert.match(app, /onProjectAdopted=\{adoptServerProject\}/)

  assert.match(bar, /onPlayToggle\(continueFromPause\?: boolean\): void/)
  assert.match(bar, /onClick=\{\(\) => props\.onPlayToggle\(true\)\}/)
  assert.match(bar, /if \(recording \|\| preCounting \|\| props\.midiRecording\) \{\s*stopRecordingAndPlayback\(\)\s*return\s*\}/)

  assert.match(sub, /mergeCrossWindowProjects\(base, current, remoteSnapshot\)\.merged/)
})

test('RenderPanel, HandoffPanel, MixerPanel, TrackList, TransportBar, and SystemDiagnosticsPanel fixes (H4-1..H4-4)', () => {
  const rp = readFileSync(join(frontendDir, 'src/components/RenderPanel.tsx'), 'utf-8')
  const hp = readFileSync(join(frontendDir, 'src/components/HandoffPanel.tsx'), 'utf-8')
  const mp = readFileSync(join(frontendDir, 'src/components/MixerPanel.tsx'), 'utf-8')
  const tl = readFileSync(join(frontendDir, 'src/components/TrackList.tsx'), 'utf-8')
  const tb = readFileSync(join(frontendDir, 'src/components/TransportBar.tsx'), 'utf-8')
  const sdp = readFileSync(join(frontendDir, 'src/components/SystemDiagnosticsPanel.tsx'), 'utf-8')

  assert.match(rp, /async function flushOrSaveProject/)
  assert.match(rp, /function handleExportLinkClick/)
  assert.match(rp, /await flushOrSaveProject\(targetProject, t\('Please save the project before converting\.'\)\)/)

  for (const file of [rp, hp, mp, tl, tb]) {
    assert.match(file, /from '\.\.\/eventStream'/)
    assert.doesNotMatch(file, /new EventSource\('\/api\/events'\)/)
  }

  assert.match(sdp, /const sfPollTimerRef = useRef<number \| null>\(null\)/)
  assert.match(sdp, /const sfPollGenRef = useRef\(0\)/)
  assert.match(sdp, /sfTrackedRef\.current\.set\(itemId, \{ graceTicks: 0 \}\)/)
  assert.match(sdp, /let pollInFlight = false/)
})

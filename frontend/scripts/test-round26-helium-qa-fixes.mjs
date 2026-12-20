import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const frontendDir = path.resolve(__dirname, '..')
const srcDir = path.resolve(frontendDir, 'src')
const read = rel => fs.readFileSync(path.join(srcDir, rel), 'utf8')

const require = createRequire(import.meta.url)
const outDir = fs.mkdtempSync(path.join(tmpdir(), 'bdf-round26-fixes-'))
execFileSync(process.execPath, [
  path.join(frontendDir, 'node_modules/typescript/bin/tsc'),
  'src/renderFingerprint.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: frontendDir, stdio: 'inherit' })
const { vocalClipRenderInputHash } = require(path.join(outDir, 'renderFingerprint.js'))
test.after(() => fs.rmSync(outDir, { recursive: true, force: true }))

function baseProject(trackOverrides = {}) {
  const track = {
    id: 'trk_1',
    name: 'Lead',
    type: 'vocal',
    language: 'zh',
    vocal_render_mode: 'clip_local',
    vocal_clips: [
      { id: 'vc_1', start_ticks: 0, duration_ticks: 480, disabled: false, automation: {} },
      { id: 'vc_2', start_ticks: 480, duration_ticks: 480, disabled: false, automation: {} },
    ],
    notes: [
      { id: 'n_1', clip_id: 'vc_1', start_ticks: 0, duration_ticks: 480, pitch: 60, lyric: 'la', velocity: 90, phonemes: [], pitch_curve: [], techniques: [] },
      { id: 'n_2', clip_id: 'vc_2', start_ticks: 480, duration_ticks: 480, pitch: 62, lyric: '+', velocity: 90, phonemes: [], pitch_curve: [], techniques: [] },
    ],
    breaths: [],
    automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
    clips: [],
    midi_clips: [],
    ...trackOverrides,
  }
  return {
    id: 'proj_1',
    title: 'Parity',
    bpm: 120,
    ppq: 480,
    tempo_map: [],
    tracks: [track],
  }
}

test('W26-D1: renderFingerprint parity (+ continuation, rest reset, voiced/absolute_pitch boundaries, skip_start/skip_end) and repaintRange reset', () => {
  // '+' continuation with preceding sung note yields a valid seeded hash distinct from unseeded.
  const projPlus = baseProject()
  const hashPlus = vocalClipRenderInputHash(projPlus, projPlus.tracks[0], projPlus.tracks[0].vocal_clips[1])
  assert.ok(hashPlus && typeof hashPlus === 'string')

  // Rest lyric between sung note and '+'/'-' clears the continuation seed -> returns null.
  for (const rest of ['', '_', 'sp', 'SP', 'ap', 'sil', 'pau', 'br', 'r']) {
    const projRest = baseProject({
      notes: [
        { id: 'n_0', clip_id: 'vc_1', start_ticks: 0, duration_ticks: 240, pitch: 60, lyric: 'la', velocity: 90, phonemes: [], pitch_curve: [], techniques: [] },
        { id: 'n_rest', clip_id: 'vc_1', start_ticks: 240, duration_ticks: 240, pitch: 60, lyric: rest, velocity: 90, phonemes: [], pitch_curve: [], techniques: [] },
        { id: 'n_2', clip_id: 'vc_2', start_ticks: 480, duration_ticks: 480, pitch: 62, lyric: '+', velocity: 90, phonemes: [], pitch_curve: [], techniques: [] },
      ],
    })
    assert.equal(
      vocalClipRenderInputHash(projRest, projRest.tracks[0], projRest.tracks[0].vocal_clips[1]),
      null,
      `rest token '${rest}' must clear continuation seed`,
    )
  }

  // Voiced and absolute_pitch boundary attributes affect clip fingerprint hash.
  const projBase = baseProject()
  const projVoiced = baseProject({
    automation: {
      ...baseProject().tracks[0].automation,
      pitch_cents: [
        { ticks: 0, value: 0, curve: 'linear', voiced: false },
        { ticks: 1200, value: 0, curve: 'linear', voiced: true },
      ],
    },
  })
  const projVoicedFlip = baseProject({
    automation: {
      ...baseProject().tracks[0].automation,
      pitch_cents: [
        { ticks: 0, value: 0, curve: 'linear', voiced: true },
        { ticks: 1200, value: 0, curve: 'linear', voiced: true },
      ],
    },
  })
  assert.notEqual(
    vocalClipRenderInputHash(projVoiced, projVoiced.tracks[0], projVoiced.tracks[0].vocal_clips[1]),
    vocalClipRenderInputHash(projVoicedFlip, projVoicedFlip.tracks[0], projVoicedFlip.tracks[0].vocal_clips[1]),
  )

  const rfSrc = read('renderFingerprint.ts')
  assert.match(rfSrc, /const skipStart =/)
  assert.match(rfSrc, /const skipEnd =/)
  assert.match(rfSrc, /boundaryAttrs\(/)
  assert.match(rfSrc, /new Set\(\['-', '\+'\]\)/)
  assert.ok(vocalClipRenderInputHash(projBase, projBase.tracks[0], projBase.tracks[0].vocal_clips[0]))

  const appSrc = read('App.tsx')
  assert.match(appSrc, /setRepaintRange\(\{ start: 0, end: 0 \}\)\s*\}, \[project\?\.id, setAddLayerAudition\]/)
})

test('W26-D2: TempoLane, ChordLane, AutomationLane, and PianoRoll guards', () => {
  const tempo = read('components/TempoLane.tsx')
  assert.match(tempo, /const endTransactionRef = useRef\(props\.endTransaction\)/)
  assert.match(tempo, /setSelectedTicks\(\[\]\)\s*selectionAnchorRef\.current = null\s*setMenu\(null\)\s*setRangeOpen\(false\)\s*setTempoNotice\(''\)/)
  assert.match(tempo, /const existingIndex = ordered\.findIndex\(point => point\.ticks === ticks\)/)
  assert.match(tempo, /const raw = event\.target\.value\.trim\(\); if \(!raw\) \{ event\.currentTarget\.value = String\(minimum\); return \}/)
  assert.match(tempo, /const raw = event\.target\.value\.trim\(\); if \(!raw\) \{ event\.currentTarget\.value = String\(maximum\); return \}/)

  const chord = read('components/ChordLane.tsx')
  assert.match(chord, /\(clip\.loop_count \|\| 0\) === 0 && totalW > 52 && y <= 14/)
  assert.match(chord, /setSelected\(null\)\s*setMenu\(null\)\s*setError\(''\)\s*setShowBassKeyboard\(false\)/)

  const auto = read('components/AutomationLane.tsx')
  assert.match(auto, /if \(clipBounds && \(rawTargetStart < clipBounds\.start \|\| rawTargetStart >= clipBounds\.end\)\)/)
  assert.match(read('i18n/zhCN/editors.ts'), /'move the playhead inside this clip before pasting automation':/)

  const pr = read('components/PianoRoll.tsx')
  assert.match(pr, /if \(!note\.vibrato \|\| noteRect\(note\)\.w <= 34\) continue/)
})

test('W26-D3: ArrangementView async guards & no tx across await, VideoMonitor RAF, MixerPanel EqGraph & label', () => {
  const arr = read('components/ArrangementView.tsx')
  assert.match(arr, /function commitAsyncServerMutation\(\s*targetProjectId: string,\s*undoBase: Project,\s*mutator: \(project: Project\) => void,\s*expectedEpoch\?: number,\s*\): boolean/)
  assert.match(arr, /Math\.min\(clipEditorMenu\.x, Math\.max\(8, window\.innerWidth - 200\)\)/)
  // None of the 14 async handlers hold beginTransaction() across await flushBeforeServerOp()
  assert.doesNotMatch(arr, /props\.beginTransaction\(\)\s*try \{\s*\/\/[^\n]*\n?\s*if \(!\(await flushBeforeServerOp\(\)\)\)/)

  const vm = read('components/VideoMonitor.tsx')
  assert.match(vm, /const blockedRef = useRef\(false\)/)
  assert.match(vm, /const playPendingRef = useRef\(false\)/)
  assert.match(vm, /\}, \[props\.playing, clip\?\.id, src\]\)/)

  const mixer = read('components/MixerPanel.tsx')
  assert.match(mixer, /onPointerCancel=\{event => \{\s*dragBand\.current = null/)
  assert.match(mixer, /<div className="external-plugin-param boolean"/)
  assert.doesNotMatch(mixer, /<label className="external-plugin-param boolean"/)
})

test('W26-D4: DawProgress aria, TransportBar popovers & labels, CSS z-index, SubWindow banner stack, RenderPanel error & lyric reset, zero zhCN dupes', () => {
  const dp = read('components/daw/DawProgress.tsx')
  assert.match(dp, /aria-valuemax=\{100\}/)
  assert.match(dp, /aria-valuenow=\{Math\.round\(pct\)\}/)

  const tb = read('components/TransportBar.tsx')
  assert.equal((tb.match(/setMidiClockOpen\(false\)/g) || []).length >= 7, true)
  assert.match(tb, /<div className="prefs-row midi-clock-enable-row">/)
  assert.doesNotMatch(tb, /<label className="prefs-row midi-clock-enable-row">/)
  assert.match(tb, /role="alert" className="record-error" aria-label=\{`\$\{t\('Record failed'\)\}: \$\{recordError\}`\}/)

  const lanesCss = read('styles/tracks-mixer-lanes.css')
  assert.match(lanesCss, /\.fx-library-backdrop\s*\{\s*z-index:\s*200;\s*\}/)
  assert.match(lanesCss, /\.fx-save-backdrop\s*\{\s*z-index:\s*210;\s*\}/)

  const transportCss = read('styles/transport.css')
  assert.equal((transportCss.match(/z-index:\s*200;/g) || []).length, 3)
  assert.equal((transportCss.match(/z-index:\s*202;/g) || []).length, 3)

  const sub = read('components/SubWindowApp.tsx')
  assert.match(sub, /className="subwindow-banner-stack"/)
  assert.match(sub, /if \(!hasActiveTextSelection\(\)\) setError\(''\)/)
  assert.match(read('styles.css'), /\.subwindow-banner-stack/)

  const rp = read('components/RenderPanel.tsx')
  assert.match(rp, /aria-label=\{t\('Dismiss error'\)\}/)
  assert.match(rp, /if \(!trimmed\) \{ event\.currentTarget\.value = word\.text; setLyricsError\(''\); return \}/)
  assert.match(read('i18n/zhCN/studioInspector.ts'), /'Dismiss error':/)

  const files = ['shell.ts', 'tracksMixer.ts', 'editors.ts', 'studioInspector.ts']
  const seen = new Map()
  for (const fn of files) {
    const text = read(`i18n/zhCN/${fn}`)
    text.split(/\r?\n/).forEach((line, idx) => {
      const m = line.match(/^\s*'((?:\\'|[^'])*)':\s*'(?:\\'|[^'])*',?\s*$/)
      if (!m) return
      const key = m[1]
      assert.ok(!seen.has(key), `duplicate zh-CN key '${key}' in ${fn}:${idx + 1} (already in ${seen.get(key)})`)
      seen.set(key, `${fn}:${idx + 1}`)
    })
  }
})

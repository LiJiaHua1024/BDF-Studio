import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const outDir = mkdtempSync(join(tmpdir(), 'bdf-studio-v04-assist-'))
execFileSync(process.execPath, [
  fileURLToPath(new URL('../node_modules/typescript/bin/tsc', import.meta.url)),
  'src/vocalAssist.ts',
  'src/renderFingerprint.ts',
  '--outDir', outDir,
  '--module', 'commonjs',
  '--target', 'es2020',
  '--skipLibCheck',
  '--ignoreConfig',
], { cwd: fileURLToPath(new URL('..', import.meta.url)), stdio: 'inherit' })

const {
  midiToNoteLabel,
  defaultBeginnerLyric,
  countBlankLyrics,
  fillBlankNoteLyrics,
  pitchComfortBand,
  analyzeTrackPitchFit,
  resolveEffectiveControlMode,
  validateFlashForm,
  decodeFlashPcmF32Stereo,
  shouldPollFlashStatus,
  extractFlashSessionId,
} = require(join(outDir, 'vocalAssist.js'))

const { vocalRenderInputHash } = require(join(outDir, 'renderFingerprint.js'))

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

test('beginner lyric helper counts and fills blank lyrics without touching sung notes', () => {
  assert.equal(defaultBeginnerLyric('zh'), '啦')
  assert.equal(defaultBeginnerLyric('en'), 'la')
  assert.equal(defaultBeginnerLyric('yue'), '啦')

  const notes = [
    { id: 'n1', start_ticks: 0, duration_ticks: 480, pitch: 60, lyric: '' },
    { id: 'n2', start_ticks: 480, duration_ticks: 480, pitch: 62, lyric: '天' },
    { id: 'n3', start_ticks: 960, duration_ticks: 480, pitch: 64, lyric: '   ' },
  ]
  assert.equal(countBlankLyrics(notes), 2)
  assert.equal(fillBlankNoteLyrics(notes, 'zh'), 2)
  assert.deepEqual(notes.map(n => n.lyric), ['啦', '天', '啦'])
  assert.equal(countBlankLyrics(notes), 0)
})

test('voice pitch comfort band and fit analysis compute suggested semitone shift', () => {
  assert.equal(midiToNoteLabel(60), 'C4')
  assert.equal(midiToNoteLabel(69), 'A4')
  const voice = {
    pitch_range_low_midi: 57,
    pitch_range_high_midi: 69,
    pitch_median_midi: 63,
  }
  const band = pitchComfortBand(voice)
  assert.deepEqual(band, { lowMidi: 57, highMidi: 69, medianMidi: 63 })

  const highNotes = [
    { pitch: 72 },
    { pitch: 74 },
    { pitch: 76 },
  ]
  const fit = analyzeTrackPitchFit(highNotes, voice, 0)
  assert.equal(fit.outOfRangeCount, 3)
  assert.equal(fit.status, 'high')
  assert.equal(fit.recommendedShift, -11)

  const fixedFit = analyzeTrackPitchFit(highNotes, voice, -11)
  assert.equal(fixedFit.outOfRangeCount, 0)
  assert.equal(fixedFit.status, 'good')
})

test('resolveEffectiveControlMode switches auto to melody only on explicit pitch edits', () => {
  const plainTrack = {
    vocal_control_mode: 'auto',
    automation: { pitch_cents: [{ ticks: 0, value: 0 }] },
    notes: [{ id: 'n1', pitch_curve: [], vibrato: null, pitch_modulation: 1 }],
  }
  assert.deepEqual(resolveEffectiveControlMode(plainTrack), {
    configured: 'auto',
    effective: 'score',
    reason: 'default',
  })

  const editedTrack = {
    ...plainTrack,
    notes: [{ id: 'n1', pitch_curve: [{ offset_ms: 100, cents: 40 }], vibrato: null, pitch_modulation: 1 }],
  }
  assert.deepEqual(resolveEffectiveControlMode(editedTrack), {
    configured: 'auto',
    effective: 'melody',
    reason: 'pitch_edits',
  })

  assert.deepEqual(resolveEffectiveControlMode({ ...editedTrack, vocal_control_mode: 'score' }), {
    configured: 'score',
    effective: 'score',
    reason: 'explicit',
  })
})

test('Flash form validation and interleaved stereo f32le decoder handle bounds and non-finite values', () => {
  assert.match(validateFlashForm({ caption: '  ', lyrics: '' }), /style caption/)
  assert.match(validateFlashForm({ caption: 'pop', lyrics: 'a'.repeat(4094) }), /4096/)
  assert.match(validateFlashForm({ caption: 'pop', duration: 900 }), /600/)
  assert.equal(validateFlashForm({ caption: 'Mandarin ballad', lyrics: '[Verse]\n啦啦', duration: 30 }), '')

  const buf = new ArrayBuffer(16)
  const view = new DataView(buf)
  view.setFloat32(0, 0.5, true)
  view.setFloat32(4, -0.5, true)
  view.setFloat32(8, 1.4, true)
  view.setFloat32(12, Number.NaN, true)
  const decoded = decodeFlashPcmF32Stereo(buf)
  assert.equal(decoded.frames, 2)
  assert.ok(Math.abs(decoded.left[0] - 0.5) < 1e-6)
  assert.ok(Math.abs(decoded.right[0] + 0.5) < 1e-6)
  assert.equal(decoded.left[1], 1)
  assert.equal(decoded.right[1], 0)

  assert.equal(shouldPollFlashStatus('queued'), true)
  assert.equal(shouldPollFlashStatus('running'), true)
  assert.equal(shouldPollFlashStatus('paused'), true)
  assert.equal(shouldPollFlashStatus('complete'), false)
  assert.equal(shouldPollFlashStatus('stopped'), false)
  assert.equal(shouldPollFlashStatus('failed'), false)
  assert.equal(extractFlashSessionId({ id: 'retake_123' }, 'old_1'), 'retake_123')
  assert.equal(extractFlashSessionId({ session: { id: 'sess_abc' } }), 'sess_abc')
  assert.equal(extractFlashSessionId({ session_id: 'sess_xyz' }), 'sess_xyz')
  assert.equal(extractFlashSessionId({ ok: true }, 'fallback_1'), 'fallback_1')
})

test('renderFingerprint matches legacy default hash and invalidates on vocal_pitch_shift or vocal_auto_shift', () => {
  const project = {
    bpm: 120,
    ppq: 480,
    tempo_map: [],
    signatures: [],
  }
  const baseTrack = {
    id: 't1',
    type: 'vocal',
    language: 'zh',
    notes: [{ id: 'n1', start_ticks: 0, duration_ticks: 480, pitch: 60, lyric: '啦', velocity: 90, phonemes: [], pitch_curve: [] }],
    automation: { pitch_cents: [] },
    breaths: [],
    vocal_clips: [],
    vocal_control_mode: 'auto',
    vocal_pitch_shift: 0,
    vocal_auto_shift: false,
  }
  const h0 = vocalRenderInputHash(project, baseTrack)
  const hLegacy = vocalRenderInputHash(project, { ...baseTrack, vocal_pitch_shift: undefined, vocal_auto_shift: undefined })
  assert.equal(h0, hLegacy)

  assert.notEqual(vocalRenderInputHash(project, { ...baseTrack, vocal_pitch_shift: -3 }), h0)
  assert.notEqual(vocalRenderInputHash(project, { ...baseTrack, vocal_auto_shift: true }), h0)
})

test('v0.4 UI components, PianoRoll opt-in defaults, and zhCN wiring remain intact', () => {
  const flashPanel = read('../src/components/FlashScorePanel.tsx')
  const pianoRoll = read('../src/components/PianoRoll.tsx')
  const renderPanel = read('../src/components/RenderPanel.tsx')
  const diagPanel = read('../src/components/SystemDiagnosticsPanel.tsx')
  const dock = read('../src/components/StudioDock.tsx')
  const app = read('../src/App.tsx')
  const zhInspector = read('../src/i18n/zhCN/studioInspector.ts')
  const zhEditors = read('../src/i18n/zhCN/editors.ts')
  const legacyStyles = read('../src/styles.css')
  const primitiveStyles = read('../src/styles/primitives.css')

  assert.match(flashPanel, /api\.exportProjectAbc/)
  assert.match(flashPanel, /api\.createFlashSession/)
  assert.match(flashPanel, /api\.importFlashSession/)
  assert.match(flashPanel, /shouldPollFlashStatus/)
  assert.match(flashPanel, /extractFlashSessionId/)
  assert.match(flashPanel, /--staged/)
  assert.match(pianoRoll, /bdf_studio_auto_fill_lyric/)
  assert.match(pianoRoll, /fillBlankNoteLyrics/)
  assert.match(pianoRoll, /pitchComfortBand/)
  assert.match(renderPanel, /bdf_vocal_polish/)
  assert.match(renderPanel, /vocal_pitch_shift/)
  assert.match(renderPanel, /vocal_auto_shift/)
  assert.match(renderPanel, /'abc'/)
  assert.match(diagPanel, /api\.flashStatus/)
  assert.match(diagPanel, /api\.soulxWorkerStatus/)
  assert.match(diagPanel, /api\.unloadSoulxWorker/)
  assert.match(dock, /flash-dock-button/)
  assert.match(app, /<FlashScorePanel/)
  assert.match(app, /voiceProfile=/)
  assert.match(zhInspector, /ACE Music v1 Flash/)
  assert.match(zhEditors, /Auto-fill lyric on new notes/)
  assert.match(primitiveStyles, /\.bdf-slider-native \{[\s\S]*?width: 100%/)
  assert.doesNotMatch(legacyStyles, /\.editor-toolbar input\[type="range"\] \{ width:/)
  assert.match(legacyStyles, /\.editor-toolbar input\[type="range"\]:not\(\.bdf-slider-native\) \{ width: 66px/)
})

test('v0.5 Stage 1 Flash expansion UI and zhCN translations are wired', () => {
  const flashPanel = read('../src/components/FlashScorePanel.tsx')
  const enhancerPanel = read('../src/components/MusicEnhancerPanel.tsx')
  const videoMonitor = read('../src/components/VideoMonitor.tsx')
  const welcomeCard = read('../src/components/FirstRunWelcomeCard.tsx')
  const app = read('../src/App.tsx')
  const zhInspector = read('../src/i18n/zhCN/studioInspector.ts')
  const zhShell = read('../src/i18n/zhCN/shell.ts')

  assert.match(flashPanel, /abc_prefix/)
  assert.match(flashPanel, /extract_vocal_midi/)
  assert.match(enhancerPanel, /enhancer-backend/)
  assert.match(enhancerPanel, /api\.musicEnhance/)
  assert.match(videoMonitor, /Video composer backend/)
  assert.match(videoMonitor, /api\.generateVideoComposerMusic/)
  assert.match(welcomeCard, /onFlashScore/)
  assert.match(app, /onFlashScore=\{startFirstRunFlash\}/)
  assert.match(zhInspector, /From ABC prefix/)
  assert.match(zhInspector, /Extract Vocal → MIDI Track/)
  assert.match(zhInspector, /Flash Score/)
  assert.match(zhShell, /Video composer backend/)
})

test('v0.5 Stage 2 DiffSinger UI, Japanese support, AI pitch overlay, and fingerprint parity', () => {
  const renderPanel = read('../src/components/RenderPanel.tsx')
  const pianoRoll = read('../src/components/PianoRoll.tsx')
  const zhInspector = read('../src/i18n/zhCN/studioInspector.ts')
  const zhEditors = read('../src/i18n/zhCN/editors.ts')

  assert.equal(defaultBeginnerLyric('ja'), 'ら')
  assert.match(renderPanel, /api\.importDiffSingerArchive/)
  assert.match(renderPanel, /api\.predictDiffSingerPitch/)
  assert.match(renderPanel, /Neural Variance \(DiffSinger\)/)
  assert.match(renderPanel, /Post-render DSP \(SoulX\)/)
  assert.match(renderPanel, /Japanese \(DiffSinger\)/)
  assert.match(pianoRoll, /api\.predictedF0/)
  assert.match(pianoRoll, /bdf-studio:predicted-f0-updated/)
  assert.match(pianoRoll, /Japanese lyrics contain unsupported character/)
  assert.match(zhInspector, /Vocal engine/)
  assert.match(zhInspector, /Predict AI Pitch/)
  assert.match(zhEditors, /Japanese lyrics contain unsupported character/)

  const baseTrack = {
    id: 't1',
    name: 'Lead',
    type: 'vocal',
    color: '#7c5cff',
    voice_id: '',
    reference_voice_path: null,
    unison_enabled: false,
    unison_offset_ms: 12,
    unison_spread: 0.5,
    unison_voices: [],
    language: 'zh',
    notes: [{ id: 'n1', start_ticks: 0, duration_ticks: 480, pitch: 60, lyric: '你', velocity: 90, phonemes: [], pitch_curve: [], techniques: [] }],
    clips: [],
    automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
    breaths: [],
    mute: false,
    solo: false,
    volume: 1,
    pan: 0,
    render_revision: 0,
  }
  const project = { id: 'p1', title: 'Test', bpm: 120, ppq: 480, tempo_map: [], tracks: [baseTrack] }
  const legacyHash = vocalRenderInputHash(project, baseTrack)
  const defaultDsHash = vocalRenderInputHash(project, {
    ...baseTrack,
    vocal_engine: 'auto',
    diffsinger_steps: 20,
    diffsinger_depth: 1.0,
    diffsinger_language: '',
  })
  assert.equal(defaultDsHash, legacyHash)

  const dsHash = vocalRenderInputHash(project, {
    ...baseTrack,
    vocal_engine: 'diffsinger',
    diffsinger_voicebank_id: 'chiaki',
    diffsinger_steps: 30,
    diffsinger_depth: 0.3,
    diffsinger_speaker_mix: { b: 0.3, a: 0.7 },
    diffsinger_language: 'ja',
  })
  assert.notEqual(dsHash, legacyHash)
})

test('v0.5 Stage 3 VoiceMix UI, PianoRoll phoneme drag, SVP import, and fingerprint invalidation', () => {
  const renderPanel = read('../src/components/RenderPanel.tsx')
  const pianoRoll = read('../src/components/PianoRoll.tsx')
  const automationLane = read('../src/components/AutomationLane.tsx')
  const apiTs = read('../src/api.ts')
  const appTsx = read('../src/App.tsx')
  const transportBar = read('../src/components/TransportBar.tsx')
  const zhInspector = read('../src/i18n/zhCN/studioInspector.ts')
  const zhEditors = read('../src/i18n/zhCN/editors.ts')
  const zhShell = read('../src/i18n/zhCN/shell.ts')

  assert.match(renderPanel, /speakers\.length >= 2/)
  assert.match(renderPanel, /VoiceMix \(spk_embed\)/)
  assert.match(renderPanel, /diffsinger_speaker_mix:\s*\{\}/)
  assert.match(renderPanel, /VoiceMix requires a multi-speaker DiffSinger voicebank/)

  assert.match(pianoRoll, /bdf_studio_show_phoneme_strip/)
  assert.match(pianoRoll, /hitPianoRollPhonemeBoundary/)
  assert.match(pianoRoll, /api\.applyPredictedPhonemes/)
  assert.match(pianoRoll, /Sync AI Phonemes/)
  assert.match(pianoRoll, /ph\.locked = true/)

  assert.match(automationLane, /isDiffSingerTrack/)
  assert.match(automationLane, /p\.locked = true/)

  assert.match(apiTs, /importSvp/)
  assert.match(apiTs, /setDiffSingerVoiceMix/)
  assert.match(apiTs, /applyPredictedPhonemes/)
  assert.match(apiTs, /updateNotePhonemeTimings/)
  assert.match(appTsx, /importSvp/)
  assert.match(appTsx, /\.svp/)
  assert.match(transportBar, /USTX \/ UFDATA \/ SVP/)
  assert.match(transportBar, /\.svp/)

  assert.match(zhInspector, /VoiceMix \(spk_embed\)/)
  assert.match(zhEditors, /Sync AI Phonemes/)
  assert.match(zhShell, /OpenUtau, UtaFormatix, or Synthesizer V vocal project/)

  const baseTrack = {
    id: 't1',
    name: 'Lead',
    type: 'vocal',
    color: '#7c5cff',
    voice_id: '',
    reference_voice_path: null,
    unison_enabled: false,
    unison_offset_ms: 12,
    unison_spread: 0.5,
    unison_voices: [],
    language: 'ja',
    vocal_engine: 'diffsinger',
    diffsinger_voicebank_id: 'chiaki',
    notes: [
      {
        id: 'n1',
        start_ticks: 0,
        duration_ticks: 480,
        pitch: 64,
        lyric: 'さ',
        velocity: 90,
        phonemes: [
          { symbol: 's', start_ms: 0, duration_ms: 90, is_vowel: false, locked: false },
          { symbol: 'a', start_ms: 90, duration_ms: 410, is_vowel: true, locked: false },
        ],
        pitch_curve: [],
        techniques: [],
      },
    ],
    clips: [],
    automation: { pitch_cents: [], dynamic: [], air: [], falsetto: [], tension: [], energy: [], volume: [], pan: [] },
    breaths: [],
    mute: false,
    solo: false,
    volume: 1,
    pan: 0,
    render_revision: 0,
  }
  const project = { id: 'p1', title: 'Test', bpm: 120, ppq: 480, tempo_map: [], tracks: [baseTrack] }
  const hBase = vocalRenderInputHash(project, baseTrack)
  const hMix = vocalRenderInputHash(project, { ...baseTrack, diffsinger_speaker_mix: { a: 0.6, b: 0.4 } })
  assert.notEqual(hMix, hBase)

  const hPhonemeDragged = vocalRenderInputHash(project, {
    ...baseTrack,
    notes: [
      {
        ...baseTrack.notes[0],
        phonemes: [
          { symbol: 's', start_ms: 0, duration_ms: 60, is_vowel: false, locked: true },
          { symbol: 'a', start_ms: 60, duration_ms: 440, is_vowel: true, locked: true },
        ],
      },
    ],
  })
  assert.notEqual(hPhonemeDragged, hBase)
})

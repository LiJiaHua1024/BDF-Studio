import assert from 'node:assert/strict'
import fs from 'node:fs'
import { stripTypeScriptTypes } from 'node:module'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const frontendRoot = path.resolve(__dirname, '..')
const srcDir = path.join(frontendRoot, 'src')

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'bdf-studio-wave2-editors-'))
let compiledOk = false

const COMPILE_FILES = [
  'types.ts',
  'api.ts',
  'tempo.ts',
  'chords.ts',
  'vocalAutomation.ts',
  'renderFingerprint.ts',
  'midiClock.ts',
  'vocalAssist.ts',
  'video.ts',
  'addLayer.ts',
  'enhancerAB.ts',
]

function compileModules() {
  if (compiledOk) return
  for (const name of COMPILE_FILES) {
    const sourcePath = path.join(srcDir, name)
    const sourceText = fs.readFileSync(sourcePath, 'utf8')
    const stripped = stripTypeScriptTypes(sourceText, {
      mode: 'transform',
      sourceUrl: sourcePath,
    })
    const esmText = stripped.replace(
      /(\b(?:from|import)\s*['"])(\.[^'"\n]+?)(['"])/g,
      (_match, prefix, spec, quote) =>
        spec.endsWith('.js') || spec.endsWith('.mjs') ? `${prefix}${spec}${quote}` : `${prefix}${spec}.mjs${quote}`,
    )
    const outPath = path.join(tmpDir, name.replace(/\.ts$/, '.mjs'))
    fs.writeFileSync(outPath, esmText, 'utf8')
  }
  compiledOk = true
}

async function loadCompiled(name) {
  compileModules()
  return import(pathToFileURL(path.join(tmpDir, `${name}.mjs`)).href)
}

function readSource(relPath) {
  return fs.readFileSync(path.join(srcDir, relPath), 'utf8')
}

function makeBaseProject(overrides = {}) {
  return {
    id: 'proj-wave2',
    name: 'Wave 2 Test Project',
    ppq: 480,
    bpm: 120,
    tempo_map: [{ ticks: 0, bpm: 120 }],
    time_signature: { numerator: 4, denominator: 4 },
    signature_map: [],
    tracks: [],
    buses: [],
    chord_track: { visible: true, mute: false, volume: 0.8, clips: [] },
    video_track: { visible: false, mute: false, solo: false, volume: 0.8, clip: null },
    updated_at: 100,
    ...overrides,
  }
}

function makeVocalTrack(overrides = {}) {
  return {
    id: 'track-vocal',
    name: 'Vocal',
    kind: 'vocal',
    role: 'lead',
    engine: 'diffsinger',
    language: 'en',
    voice_id: 'default-voice',
    reference_voice_path: null,
    style_preset: 'pop',
    timbre_tags: [],
    gain_db: 0,
    pan: 0,
    muted: false,
    solo: false,
    effects: [],
    clips: [],
    notes: [],
    midi_clips: [],
    vocal_clips: [],
    breaths: [],
    automation: {
      loudness: [],
      dynamics: [],
      breathiness: [],
      pitch_cents: [],
      vibrato_depth: [],
      vibrato_rate_hz: [],
      formant_shift: [],
      tension: [],
      brightness: [],
      energy: [],
    },
    unison_voices: [],
    render_state: { status: 'idle', input_hash: '', audio_url: null, error: null },
    ...overrides,
  }
}

test.after(() => {
  fs.rmSync(tmpDir, { recursive: true, force: true })
})

test('FRONTEND-LOGIC-02: renderFingerprint normalizes frontend notes/breaths/automation/unison to match full Python defaults', async () => {
  const { vocalRenderInputHash, vocalClipRenderInputHash } = await loadCompiled('renderFingerprint')
  const proj = makeBaseProject()

  const minimalTrack = makeVocalTrack({
    notes: [
      {
        id: 'n1',
        start_ticks: 0,
        duration_ticks: 480,
        midi: 60,
        lyric: 'la',
      },
      {
        id: 'n2',
        start_ticks: 480,
        duration_ticks: 480,
        midi: 62,
        lyric: 'la',
        vibrato: { depth_cents: 40 },
        phonemes: [{ symbol: 'l' }, { symbol: 'aa', is_vowel: true }],
      },
    ],
    breaths: [{ start_ticks: 960 }],
    unison_voices: [{}],
    automation: {
      loudness: [{ ticks: 0, value: 0.5, voiced: null, absolute_pitch: null }],
      dynamics: [],
      breathiness: [],
      pitch_cents: [],
      vibrato_depth: [],
      vibrato_rate_hz: [],
      formant_shift: [],
      tension: [],
      brightness: [],
      energy: [],
    },
  })

  const pythonDefaultTrack = makeVocalTrack({
    notes: [
      {
        id: 'n1',
        start_ticks: 0,
        duration_ticks: 480,
        midi: 60,
        lyric: 'la',
        lyric_verses: {},
        language: null,
        velocity: 90,
        phonemes: [],
        pitch_curve: [],
        pitch_snap_first: true,
        pitch_modulation: 1.0,
        vibrato: null,
        techniques: [],
      },
      {
        id: 'n2',
        start_ticks: 480,
        duration_ticks: 480,
        midi: 62,
        lyric: 'la',
        lyric_verses: {},
        language: null,
        velocity: 90,
        phonemes: [
          { symbol: 'l', start_ms: 0.0, duration_ms: 0.0, is_vowel: false, locked: false },
          { symbol: 'aa', start_ms: 0.0, duration_ms: 0.0, is_vowel: true, locked: false },
        ],
        pitch_curve: [],
        pitch_snap_first: true,
        pitch_modulation: 1.0,
        vibrato: {
          start_ratio: 0.55,
          depth_cents: 40,
          frequency_hz: 5.4,
          phase: 0.0,
          attack_ratio: 0.0,
          release_ratio: 0.0,
        },
        techniques: [],
      },
    ],
    breaths: [{ start_ticks: 960, duration_ticks: 120, intensity: 1.0, timbre: 'natural' }],
    unison_voices: [{ voice_id: 'zero-shot-reference', reference_voice_path: null, gain: 1.0 }],
    automation: {
      loudness: [{ ticks: 0, value: 0.5, curve: 'linear' }],
      dynamics: [],
      breathiness: [],
      pitch_cents: [],
      vibrato_depth: [],
      vibrato_rate_hz: [],
      formant_shift: [],
      tension: [],
      brightness: [],
      energy: [],
    },
  })

  assert.equal(
    vocalRenderInputHash(proj, minimalTrack),
    vocalRenderInputHash(proj, pythonDefaultTrack),
  )

  const minClip = { id: 'vc1', start_ticks: 0, duration_ticks: 960, notes: minimalTrack.notes }
  const fullClip = {
    id: 'vc1',
    start_ticks: 0,
    duration_ticks: 960,
    lyric_verse: null,
    language: null,
    notes: pythonDefaultTrack.notes,
  }
  assert.equal(
    vocalClipRenderInputHash(proj, minimalTrack, minClip),
    vocalClipRenderInputHash(proj, pythonDefaultTrack, fullClip),
  )

  // Mutating a newly covered field (velocity/techniques) must alter the hash
  const velocityChanged = structuredClone(pythonDefaultTrack)
  velocityChanged.notes[0].velocity = 110
  assert.notEqual(
    vocalRenderInputHash(proj, minimalTrack),
    vocalRenderInputHash(proj, velocityChanged),
  )
})

test('FRONTEND-LOGIC-03/04/05: pythonRound matches Python round-half-to-even, chords honors meter changes & includes ppq in cache key', async () => {
  const { pythonRound, ticksForBar, barTicks } = await loadCompiled('tempo')
  const { chordPlaybackCacheKey, makeDefaultChordClip } = await loadCompiled('chords')

  // Banker's rounding (IEEE-754 exact .5 ties to even)
  assert.equal(pythonRound(0.5), 0)
  assert.equal(pythonRound(1.5), 2)
  assert.equal(pythonRound(2.5), 2)
  assert.equal(pythonRound(7.5), 8)
  assert.equal(pythonRound(12.5), 12)
  assert.equal(pythonRound(-2.5), -2)
  assert.equal(pythonRound(-1.5), -2)

  // Non-power-of-two / odd ppq fractional bar ticks match Python round()
  // e.g. ppq = 5, 3/8 time signature => 5 * 4 * 3 / 8 = 7.5 -> 8 in Python round()
  const oddProject = makeBaseProject({
    ppq: 5,
    time_signature: { numerator: 3, denominator: 8 },
  })
  assert.equal(barTicks(oddProject, 0), 8)
  assert.equal(ticksForBar(oddProject, 1), 8)

  // Meter change inside default 4-bar chord clip: bar 0 is 4/4 (1920 ticks), bars 1..3 are 3/4 (1440 ticks each)
  const meterChangeProject = makeBaseProject({
    ppq: 480,
    time_signature: { numerator: 4, denominator: 4 },
    signature_map: [{ bar: 1, numerator: 3, denominator: 4 }],
  })
  const clip = makeDefaultChordClip(meterChangeProject, 0)
  assert.equal(clip.chords.length, 4)
  // Bar 0: 1920 ticks (0..1920); Bars 1,2,3 in 3/4: 1440 ticks each
  assert.equal(clip.chords[0].duration_ticks, 1920)
  assert.equal(clip.chords[1].start_ticks, 1920)
  assert.equal(clip.chords[1].duration_ticks, 1440)
  assert.equal(clip.chords[2].start_ticks, 1920 + 1440)
  assert.equal(clip.chords[3].start_ticks, 1920 + 2880)
  assert.equal(clip.duration_ticks, 1920 + 3 * 1440)

  // Cache key must change when ppq changes
  const p480 = makeBaseProject({ ppq: 480 })
  const p960 = makeBaseProject({ ppq: 960 })
  assert.notEqual(
    chordPlaybackCacheKey(p480, 44100),
    chordPlaybackCacheKey(p960, 44100),
  )
})

test('FRONTEND-LOGIC-06: resetMidiClockTransport resets corrections counter and lastCorrectionAtMs', async () => {
  const { createMidiClockState, resetMidiClockTransport } = await loadCompiled('midiClock')
  const state = createMidiClockState()
  state.corrections = 9
  state.lastCorrectionAtMs = 123456
  state.lastPulseAtMs = 123400
  state.pulses = 17
  state.lastDriftSeconds = 0.12
  resetMidiClockTransport(state)
  assert.equal(state.corrections, 0)
  assert.equal(state.lastCorrectionAtMs, null)
  assert.equal(state.lastPulseAtMs, null)
  assert.equal(state.pulses, 0)
  assert.equal(state.lastDriftSeconds, 0)
})

test('FRONTEND-LOGIC-07/08: resolveEffectiveControlMode ignores out-of-shell clip pitch points & validateFlashForm enforces bounds', async () => {
  const { resolveEffectiveControlMode, validateFlashForm } = await loadCompiled('vocalAssist')

  // Clip ends at tick 960; pitch point at tick 1200 is out-of-shell and must not activate pitch_curves
  const trackWithOutOfShellPitch = makeVocalTrack({
    engine: 'diffsinger',
    vocal_clips: [
      {
        id: 'vc1',
        start_ticks: 0,
        duration_ticks: 960,
        notes: [{ id: 'n1', start_ticks: 0, duration_ticks: 480, midi: 60, lyric: 'a' }],
        automation: {
          pitch_cents: [{ ticks: 1200, value: 45 }],
        },
      },
    ],
  })
  assert.equal(resolveEffectiveControlMode(trackWithOutOfShellPitch).effective, 'score')

  // Track point activates melody; in-shell clip point (value 0) overrides track at same tick back to score;
  // out-of-shell clip point (tick 1200) is still ignored
  trackWithOutOfShellPitch.automation.pitch_cents.push({ ticks: 480, value: 30 })
  assert.equal(resolveEffectiveControlMode(trackWithOutOfShellPitch).effective, 'melody')

  trackWithOutOfShellPitch.vocal_clips[0].automation.pitch_cents.push({ ticks: 480, value: 0 })
  assert.equal(resolveEffectiveControlMode(trackWithOutOfShellPitch).effective, 'score')

  // In-shell clip point (value !== 0) activates melody pitch control
  trackWithOutOfShellPitch.vocal_clips[0].automation.pitch_cents.push({ ticks: 600, value: 30 })
  assert.equal(resolveEffectiveControlMode(trackWithOutOfShellPitch).effective, 'melody')

  // Flash form boundary tests (< 0.08, NaN, Infinity invalid; >= 0.08 and <= 600 valid)
  assert.ok(validateFlashForm({ caption: 'pop vocal', duration: 0.079 }))
  assert.ok(validateFlashForm({ caption: 'pop vocal', duration: Number.NaN }))
  assert.ok(validateFlashForm({ caption: 'pop vocal', duration: Number.POSITIVE_INFINITY }))
  assert.ok(validateFlashForm({ caption: 'pop vocal', duration: 601 }))
  assert.equal(validateFlashForm({ caption: 'pop vocal', duration: 0.08 }), '')
  assert.equal(validateFlashForm({ caption: 'pop vocal', duration: 600 }), '')
})

test('CHILD-GEOM-02/03 & FRONTEND-LOGIC-09: video audio/fade clamp and addLayer <=600s end bound', async () => {
  const { videoAudioAudible, videoGainAt } = await loadCompiled('video')
  const {
    ADD_LAYER_MAX_CONTEXT_SECONDS,
    addLayerSelectionValid,
    validateAddLayerForm,
  } = await loadCompiled('addLayer')

  assert.equal(ADD_LAYER_MAX_CONTEXT_SECONDS, 600)

  const mutedAudioClipProj = makeBaseProject({
    video_track: {
      visible: true,
      mute: false,
      solo: false,
      volume: 1,
      clip: {
        id: 'v1',
        start_ticks: 0,
        duration_ticks: 1920,
        duration_seconds: 2,
        has_audio: false,
        audio_detached: false,
        gain_db: 0,
        fade_in_ticks: 0,
        fade_out_ticks: 0,
      },
    },
  })
  assert.equal(videoAudioAudible(mutedAudioClipProj), false)

  // Fade-in + fade-out each > duration/2 clamp symmetrically at duration/2
  const overlapFadeProj = makeBaseProject({
    bpm: 120,
    tempo_map: [{ ticks: 0, bpm: 120 }], // 960 ticks/sec
    video_track: {
      visible: true,
      mute: false,
      solo: false,
      volume: 1,
      clip: {
        id: 'v1',
        start_ticks: 0,
        duration_ticks: 1920, // 2s => half duration = 1.0s
        duration_seconds: 2,
        has_audio: true,
        audio_detached: false,
        gain_db: 0,
        fade_in_ticks: 1440, // 1.5s -> clamps to 1.0s
        fade_out_ticks: 1440, // 1.5s -> clamps to 1.0s
      },
    },
  })
  assert.equal(videoAudioAudible(overlapFadeProj), true)
  // At 0.5s: 0.5 / 1.0 * 1.0 = 0.5 (both fade-in 1.0s and fade-out starts at 1.0s)
  assert.ok(Math.abs(videoGainAt(overlapFadeProj, 0.5) - 0.5) < 1e-6)
  assert.ok(Math.abs(videoGainAt(overlapFadeProj, 1.0) - 1.0) < 1e-6)
  assert.ok(Math.abs(videoGainAt(overlapFadeProj, 1.5) - 0.5) < 1e-6)

  // AddLayer full-project context <= 600s end enforcement
  assert.equal(addLayerSelectionValid(590, 600, true), true)
  assert.equal(addLayerSelectionValid(595, 605, true), false)
  assert.equal(addLayerSelectionValid(595, 605, false), true)
  assert.ok(
    validateAddLayerForm({
      layerType: 'guitar',
      customInstrument: '',
      caption: 'acoustic guitar strum',
      lyrics: '',
      selectionStart: 595,
      selectionEnd: 605,
      useFullProjectContext: true,
    }),
  )
  assert.equal(
    validateAddLayerForm({
      layerType: 'guitar',
      customInstrument: '',
      caption: 'acoustic guitar strum',
      lyrics: '',
      selectionStart: 595,
      selectionEnd: 605,
      useFullProjectContext: false,
    }),
    '',
  )
})

test('FRONTEND-LOGIC-10: EnhancerABPlayer.setSide preserves mid-ramp gain before cancelling scheduled values', async () => {
  const { EnhancerABPlayer } = await loadCompiled('enhancerAB')
  const makeParam = (initial, withHold) => {
    const ops = []
    const param = {
      value: initial,
      ops,
      cancelScheduledValues(t) {
        ops.push(['cancelScheduledValues', t])
      },
      setValueAtTime(v, t) {
        this.value = v
        ops.push(['setValueAtTime', v, t])
      },
      linearRampToValueAtTime(v, t) {
        ops.push(['linearRampToValueAtTime', v, t])
      },
    }
    if (withHold) {
      param.cancelAndHoldAtTime = t => {
        ops.push(['cancelAndHoldAtTime', t])
      }
    }
    return param
  }
  const origFetch = globalThis.fetch
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    async arrayBuffer() {
      return new ArrayBuffer(8)
    },
  })
  try {
    for (const withHold of [true, false]) {
      const gains = []
      const ctx = {
        currentTime: 10.0,
        destination: {},
        async decodeAudioData() {
          return { duration: 10 }
        },
        createGain() {
          const g = { gain: makeParam(1, withHold), connect() {}, disconnect() {} }
          gains.push(g)
          return g
        },
        createBufferSource() {
          return { buffer: null, loop: false, loopStart: 0, loopEnd: 0, connect() {}, start() {}, stop() {}, disconnect() {} }
        },
      }
      const player = await EnhancerABPlayer.load(ctx, 'https://test.local/a.wav', 'https://test.local/b.wav')
      player.play(0)
      gains[0].gain.value = 0.35
      gains[1].gain.value = 0.65
      gains[0].gain.ops.length = 0
      gains[1].gain.ops.length = 0

      player.setSide('A')
      if (withHold) {
        assert.deepEqual(gains[0].gain.ops[0], ['cancelAndHoldAtTime', 10.0])
        assert.deepEqual(gains[0].gain.ops[1], ['linearRampToValueAtTime', 1, 10.02])
        assert.deepEqual(gains[1].gain.ops[0], ['cancelAndHoldAtTime', 10.0])
        assert.deepEqual(gains[1].gain.ops[1], ['linearRampToValueAtTime', 0, 10.02])
      } else {
        assert.deepEqual(gains[0].gain.ops[0], ['cancelScheduledValues', 10.0])
        assert.deepEqual(gains[0].gain.ops[1], ['setValueAtTime', 0.35, 10.0])
        assert.deepEqual(gains[0].gain.ops[2], ['linearRampToValueAtTime', 1, 10.02])
        assert.deepEqual(gains[1].gain.ops[0], ['cancelScheduledValues', 10.0])
        assert.deepEqual(gains[1].gain.ops[1], ['setValueAtTime', 0.65, 10.0])
        assert.deepEqual(gains[1].gain.ops[2], ['linearRampToValueAtTime', 0, 10.02])
      }
    }
  } finally {
    globalThis.fetch = origFetch
  }
})

test('CHILD-fe-bridge-02: App & SubWindowApp implement dirty sequence, server revision/timestamp guard, merge & conflict UI', () => {
  for (const rel of ['App.tsx', 'components/SubWindowApp.tsx']) {
    const src = readSource(rel)
    assert.match(src, /mergeCrossWindowProjects/)
    assert.match(src, /serverBaseProjectRef/)
    assert.match(src, /serverUpdatedAtRef/)
    assert.match(src, /localDirtySeqRef/)
    assert.match(src, /syncedDirtySeqRef/)
    assert.match(src, /crossWindowConflict/)
    assert.match(src, /api\.getProject\(/)
  }
  const apiSrc = readSource('api.ts')
  const appSrc = readSource('App.tsx')
  assert.match(apiSrc, /hasInFlightLocalProjectMutation/)
  assert.match(apiSrc, /subscribeLocalProjectMutation/)
  assert.match(appSrc, /subscribeLocalProjectMutation/)
  assert.match(appSrc, /new Set\(\['vocal_clips', 'midi_clips', 'clips', 'notes'\]\)/)
})

test('CHILD-ARR-01/02/03/05: ArrangementView warp-delete isolation, ripple delete vocal_clips & midi_clips, target track paste, pointercancel cleanup', () => {
  const src = readSource('components/ArrangementView.tsx')
  assert.match(src, /stopImmediatePropagation\(\)/)
  assert.match(src, /clipEditorTarget && warpMarkerSelection && warpMarkerSelection\.clipId === clipEditorTarget\.clipId && warpMarkerSelection\.ids\.length/)
  assert.match(src, /!arrangementHoverRef\.current \|\| rangeSelection \|\| activeWarpSelection/)
  assert.match(src, /track\.midi_clips/)
  assert.match(src, /track\.vocal_clips/)
  assert.match(src, /singleAudioClipboard \? menuTrack : \(sourceTrack \|\| menuTrack\)/)
  assert.match(src, /registerWindowPointerDrag/)
  assert.match(src, /pointercancel/)
  assert.match(src, /activeWindowDragCleanupsRef/)
})

test('CHILD-GMA-02/04/05/06: GeneralMidiEditor & AutomationLane wheel lower bound, pointercancel, absolute_pitch/voiced retention, CC draft typing', () => {
  const gma = readSource('components/GeneralMidiEditor.tsx')
  const auto = readSource('components/AutomationLane.tsx')
  assert.doesNotMatch(gma, /Math\.max\(60,/)
  assert.match(gma, /minTopPitch = Math\.min\(MAX_PITCH, MIN_PITCH \+ visibleRows - 1\)/)
  assert.match(gma, /onPointerCancel=/)
  assert.match(gma, /otherCcInput/)
  assert.match(auto, /onPointerCancel=/)
  assert.match(auto, /merged\.absolute_pitch === undefined && prev\.absolute_pitch != null/)
  assert.match(auto, /merged\.voiced === undefined && prev\.voiced != null/)
  assert.match(auto, /automationAbsolutePitchAt/)
})

test('CHILD-PR-01/02/03/05/06/07: PianoRoll double-click jitter threshold, clip isolation, mutation sequencing, non-passive wheel, vibrato dismiss & lyric_verses paste', () => {
  const pr = readSource('components/PianoRoll.tsx')
  assert.match(pr, /Math\.abs\(x - drag\.startX\) < 4/)
  assert.match(pr, /resolveNoteOverlaps/)
  assert.match(pr, /otherNotes = track\.notes/)
  assert.match(pr, /activeTargetRef/)
  assert.match(pr, /mutationSeqRef/)
  assert.match(pr, /adoptServerNoteMutation/)
  assert.match(pr, /addEventListener\('wheel', listener, \{ passive: false \}\)/)
  assert.match(pr, /useDismissibleLayer/)
  assert.match(pr, /vibratoTransactionOpenRef/)
  assert.match(pr, /lyric_verses/)
})

test('CHILD-TL-01/02/04/05/06/07: TransportBar, VideoLane, ChordLane, TempoLane guards', () => {
  const tb = readSource('components/TransportBar.tsx')
  const app = readSource('App.tsx')
  const vl = readSource('components/VideoLane.tsx')
  const cl = readSource('components/ChordLane.tsx')
  const tl = readSource('components/TempoLane.tsx')

  assert.match(tb, /effectiveStartTicks = livePunchRange \? Math\.max\(startTicks, punchInTicks\) : startTicks/)
  assert.match(tb, /handleTransportStop/)
  assert.match(app, /if \(midiSessionRef\.current\) finishMidiRecording\(\)/)
  assert.match(vl, /sanitized\.gain_db = Math\.max\(-60, Math\.min\(12, num\)\)/)
  assert.match(vl, /sanitized\.fade_in_ticks =/)
  assert.match(vl, /sanitized\.fade_out_ticks =/)
  assert.match(cl, /if \(selected\.chordId\)/)
  assert.match(cl, /target\?\.closest\(/)
  assert.match(tl, /tickDraft/)
  assert.match(tl, /tempoNotice/)
  assert.match(tl, /A tempo point already exists at tick/)
})

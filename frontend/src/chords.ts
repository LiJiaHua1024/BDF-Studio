import type { ChordClip, ChordEvent, Project } from './types'
import { barTicks, pythonRound, ticksToSeconds, tickDurationSeconds } from './tempo'

export const CHORD_QUALITY_INTERVALS: Record<string, number[]> = {
  major: [0, 4, 7], minor: [0, 3, 7], dominant7: [0, 4, 7, 10], major7: [0, 4, 7, 11], minor7: [0, 3, 7, 10],
  diminished: [0, 3, 6], augmented: [0, 4, 8], sus2: [0, 2, 7], sus4: [0, 5, 7],
  // Extended chord qualities supported by BDF Studio.
  major6: [0, 4, 7, 9], minor6: [0, 3, 7, 9], half_diminished7: [0, 3, 6, 10], diminished7: [0, 3, 6, 9],
  dominant7sus4: [0, 5, 7, 10], add9: [0, 4, 7, 14], minor_add9: [0, 3, 7, 14],
  dominant9: [0, 4, 7, 10, 14], major9: [0, 4, 7, 11, 14], minor9: [0, 3, 7, 10, 14],
}
export const CHORD_ROOT_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
const CHORD_FLAT_ROOT_NAMES = ['C', 'Db', 'D', 'Eb', 'E', 'F', 'Gb', 'G', 'Ab', 'A', 'Bb', 'B']
const CHORD_MAJOR_FLAT_ROOTS = new Set([5, 10, 3, 8, 1, 6])
const CHORD_MINOR_FLAT_ROOTS = new Set([2, 7, 0, 5, 10, 3])

function chordRootNamesForKey(root: number, scaleType = 'major'): string[] {
  const norm = ((Math.round(root) % 12) + 12) % 12
  const lower = (scaleType || 'major').toLowerCase()
  const isMinor = lower.includes('minor') || lower === 'dorian' || lower === 'phrygian' || lower === 'locrian' || lower === 'blues'
  return (isMinor ? CHORD_MINOR_FLAT_ROOTS.has(norm) : CHORD_MAJOR_FLAT_ROOTS.has(norm))
    ? CHORD_FLAT_ROOT_NAMES
    : CHORD_ROOT_NAMES
}

export function chordPitchClasses(chord: ChordEvent): number[] {
  return Array.from(new Set((CHORD_QUALITY_INTERVALS[chord.quality] || CHORD_QUALITY_INTERVALS.major).map(interval => (((chord.root + interval) % 12) + 12) % 12))).sort((a, b) => a - b)
}

export function chordLabel(chord: ChordEvent, keyRoot?: number, keyScale = 'major'): string {
  const suffix: Record<string, string> = { major: '', minor: 'm', dominant7: '7', major7: 'maj7', minor7: 'm7', diminished: 'dim', augmented: 'aug', sus2: 'sus2', sus4: 'sus4', major6: '6', minor6: 'm6', half_diminished7: 'm7♭5', diminished7: 'dim7', dominant7sus4: '7sus4', add9: 'add9', minor_add9: 'madd9', dominant9: '9', major9: 'maj9', minor9: 'm9' }
  const names = keyRoot !== undefined ? chordRootNamesForKey(keyRoot, keyScale) : CHORD_ROOT_NAMES
  const rootName = names[((chord.root % 12) + 12) % 12]
  const label = `${rootName}${suffix[chord.quality] ?? chord.quality}`
  return chord.bass_pc !== null && chord.bass_pc !== undefined && chord.bass_pc !== chord.root ? `${label}/${names[((chord.bass_pc % 12) + 12) % 12]}` : label
}

export function chordVoicing(chord: ChordEvent): number[] {
  const pcs = chordPitchClasses(chord)
  if (chord.bass_pc === null || chord.bass_pc === undefined || chord.bass_pc === chord.root) {
    const rootMidi = 48 + chord.root
    const notes = (CHORD_QUALITY_INTERVALS[chord.quality] || CHORD_QUALITY_INTERVALS.major).map(interval => rootMidi + interval)
    if (notes.length === 3) notes.push(rootMidi + 12)
    return Array.from(new Set(notes)).sort((a, b) => a - b)
  }
  const bass = 36 + chord.bass_pc
  const compact: number[] = []
  for (const pc of pcs) {
    const candidates: number[] = []
    for (let octave = 4; octave < 7; octave++) {
      const midi = octave * 12 + pc
      if (midi > bass + 2 && midi <= bass + 24) candidates.push(midi)
    }
    if (candidates.length) compact.push(Math.min(...candidates))
  }
  return Array.from(new Set([bass, ...compact])).sort((a, b) => a - b)
}

export function defaultChordTrack() {
  return { visible: true, mute: false, volume: 0.8, clips: [] }
}

export function chordTrack(project: Project) {
  if (!project.chord_track) project.chord_track = defaultChordTrack()
  return project.chord_track
}

export function activeChordAt(project: Project, ticks: number): ChordEvent | null {
  const state = project.chord_track
  if (!state) return null
  for (const clip of [...state.clips].sort((a, b) => a.start_ticks - b.start_ticks)) {
    const cycle = Math.max(1, clip.duration_ticks)
    const total = cycle * ((clip.loop_count || 0) + 1)
    if (ticks < clip.start_ticks || ticks >= clip.start_ticks + total) continue
    const local = (ticks - clip.start_ticks) % cycle
    for (const chord of [...clip.chords].sort((a, b) => a.start_ticks - b.start_ticks)) {
      if (chord.start_ticks <= local && local < chord.start_ticks + chord.duration_ticks) return chord
    }
  }
  return null
}

export function expandedChordEvents(project: Project): { startTicks: number; durationTicks: number; chord: ChordEvent }[] {
  const out: { startTicks: number; durationTicks: number; chord: ChordEvent }[] = []
  for (const clip of project.chord_track?.clips || []) {
    for (let repeat = 0; repeat <= (clip.loop_count || 0); repeat++) {
      for (const chord of clip.chords) out.push({ startTicks: clip.start_ticks + repeat * clip.duration_ticks + chord.start_ticks, durationTicks: chord.duration_ticks, chord })
    }
  }
  return out
}

function pianoNote(sampleRate: number, midi: number, durationSeconds: number): Float32Array {
  const frequency = 440 * Math.pow(2, (midi - 69) / 12)
  const tail = Math.min(1.65, 0.55 + 110 / Math.max(55, frequency))
  const length = Math.max(16, Math.round((durationSeconds + tail) * sampleRate))
  const out = new Float32Array(length)
  const stiffness = 0.00022 * Math.pow(110 / Math.max(55, frequency), 1.4)
  const keyRelease = Math.min(durationSeconds, Math.max(0.03, durationSeconds))
  const dt = 1 / sampleRate
  const releaseStartIndex = Math.floor(keyRelease * sampleRate) + 1
  const releaseFirstGain = Math.exp(-Math.max(0, releaseStartIndex * dt - keyRelease) / 0.16)
  const releaseMul = Math.exp(-dt / 0.16)
  const attackMul = Math.exp(-dt / 0.0045)
  const decayBase = 1 + 2 * (110 / Math.max(55, frequency))

  // Hoist per-harmonic oscillator constants out of the sample loop and step via damped complex rotation.
  const harmonics: { rc: number; rs: number; re: number; im: number }[] = []
  for (let harmonic = 1; harmonic <= 8; harmonic++) {
    const partial = frequency * harmonic * Math.sqrt(1 + stiffness * harmonic * harmonic)
    if (partial > sampleRate * 0.45) break
    const decay = decayBase / Math.pow(harmonic, 0.78)
    const r = Math.exp(-dt / decay)
    const w = 2 * Math.PI * partial * dt
    const amp = 0.16 / Math.pow(harmonic, 1.28)
    harmonics.push({
      rc: r * Math.cos(w),
      rs: r * Math.sin(w),
      re: amp,
      im: 0,
    })
  }

  const harmonicCount = harmonics.length
  let attackExp = 1
  let releaseGain = 1
  for (let index = 0; index < length; index++) {
    if (index === releaseStartIndex) releaseGain = releaseFirstGain
    else if (index > releaseStartIndex) releaseGain *= releaseMul
    const envelope = (1 - attackExp) * releaseGain
    let sample = 0
    for (let h = 0; h < harmonicCount; h++) {
      const state = harmonics[h]
      sample += state.im
      const nextRe = state.re * state.rc - state.im * state.rs
      const nextIm = state.re * state.rs + state.im * state.rc
      state.re = nextRe
      state.im = nextIm
    }
    out[index] = sample * envelope
    attackExp *= attackMul
  }

  let peak = 0
  for (let index = 0; index < out.length; index++) peak = Math.max(peak, Math.abs(out[index]))
  if (peak > 0) for (let index = 0; index < out.length; index++) out[index] = out[index] / peak * 0.23
  return out
}

const chordBufferCache = new Map<string, Promise<AudioBuffer>>()

export function chordPlaybackCacheKey(project: Project, sampleRate: number): string {
  return JSON.stringify({ sampleRate, ppq: project.ppq, bpm: project.bpm, tempo: project.tempo_map, clips: project.chord_track?.clips || [] })
}

export function renderChordPlaybackBuffer(ctx: BaseAudioContext, project: Project): Promise<AudioBuffer> {
  const key = chordPlaybackCacheKey(project, ctx.sampleRate)
  const cached = chordBufferCache.get(key)
  if (cached) return cached
  const promise = Promise.resolve().then(() => {
    const events = expandedChordEvents(project)
    let latest = 0
    const notes: { start: number; duration: number; midi: number }[] = []
    for (const event of events) {
      const start = ticksToSeconds(project, event.startTicks)
      const duration = Math.max(0.03, tickDurationSeconds(project, event.startTicks, event.durationTicks))
      latest = Math.max(latest, start + duration)
      for (const midi of chordVoicing(event.chord)) notes.push({ start, duration, midi })
    }
    const length = Math.max(1, Math.ceil((latest + 1.8) * ctx.sampleRate) + 1)
    const buffer = ctx.createBuffer(2, length, ctx.sampleRate)
    const left = buffer.getChannelData(0)
    const right = buffer.getChannelData(1)
    const notePcmCache = new Map<string, Float32Array>()
    for (const note of notes) {
      const cacheKey = `${note.midi}:${Math.round(note.duration * 1000)}`
      let pcm = notePcmCache.get(cacheKey)
      if (!pcm) {
        pcm = pianoNote(ctx.sampleRate, note.midi, note.duration)
        notePcmCache.set(cacheKey, pcm)
      }
      const offset = Math.round(note.start * ctx.sampleRate)
      const count = Math.min(pcm.length, length - offset)
      const spread = (note.midi % 5 - 2) * 0.025
      for (let index = 0; index < count; index++) {
        left[offset + index] += pcm[index] * (1 - Math.max(0, spread))
        right[offset + index] += pcm[index] * (1 + Math.min(0, spread))
      }
    }
    let peak = 0
    for (let index = 0; index < length; index++) peak = Math.max(peak, Math.abs(left[index]), Math.abs(right[index]))
    if (peak > 0.82) for (let index = 0; index < length; index++) { left[index] *= 0.82 / peak; right[index] *= 0.82 / peak }
    return buffer
  })
  chordBufferCache.set(key, promise)
  promise.catch(() => chordBufferCache.delete(key))
  if (chordBufferCache.size > 12) {
    const first = chordBufferCache.keys().next().value
    if (first) chordBufferCache.delete(first)
  }
  return promise
}

export function makeDefaultChordClip(project: Project, startTicks: number): ChordClip {
  const start = Math.max(0, pythonRound(startTicks))
  const defaults: [number, string][] = [[0, 'major'], [9, 'minor'], [5, 'major'], [7, 'major']]
  let cursor = 0
  const chords = defaults.map(([root, quality]) => {
    const measure = barTicks(project, start + cursor)
    const chord = {
      id: `chord_${crypto.randomUUID().slice(0, 12)}`,
      start_ticks: cursor,
      duration_ticks: measure,
      root,
      quality,
      bass_pc: null,
    }
    cursor += measure
    return chord
  })
  return {
    id: `chordclip_${crypto.randomUUID().slice(0, 12)}`,
    start_ticks: start,
    duration_ticks: Math.max(1, cursor),
    loop_count: 0,
    chords,
  }
}

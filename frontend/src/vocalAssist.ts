import type { Note, Track, VoiceProfile } from './types'

export const MAX_FLASH_PROMPT_CHARS = 4096

const NOTE_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']

export function midiToNoteLabel(midi: number): string {
  const rounded = Math.round(Number(midi))
  if (!Number.isFinite(rounded)) return '—'
  const pc = ((rounded % 12) + 12) % 12
  const octave = Math.floor(rounded / 12) - 1
  return `${NOTE_NAMES[pc]}${octave}`
}

export function defaultBeginnerLyric(language?: string | null): string {
  const normalized = (language || '').trim().toLowerCase()
  if (['en', 'en-us', 'en-gb', 'english'].includes(normalized)) return 'la'
  if (['ja', 'jp', 'japanese'].includes(normalized)) return 'ら'
  return '啦'
}

export function countBlankLyrics(notes: readonly Note[]): number {
  let blanks = 0
  for (const note of notes) {
    if (!(note.lyric || '').trim()) blanks += 1
  }
  return blanks
}

export function fillBlankNoteLyrics(notes: Note[], language?: string | null): number {
  const token = defaultBeginnerLyric(language)
  let changed = 0
  for (const note of notes) {
    if (!(note.lyric || '').trim()) {
      note.lyric = token
      note.phonemes = []
      changed += 1
    }
  }
  return changed
}

export function withFilledBlankNoteLyrics(notes: readonly Note[], language?: string | null): { notes: Note[]; changed: number } {
  const token = defaultBeginnerLyric(language)
  let changed = 0
  const next = notes.map(note => {
    if (!(note.lyric || '').trim()) {
      changed += 1
      return { ...note, lyric: token, phonemes: [] }
    }
    return note
  })
  return { notes: next, changed }
}

export interface PitchComfortBand {
  lowMidi: number
  highMidi: number
  medianMidi: number
}

export function pitchComfortBand(voice?: VoiceProfile | null): PitchComfortBand | null {
  if (!voice) return null
  const low = voice.pitch_range_low_midi
  const high = voice.pitch_range_high_midi
  const median = voice.pitch_median_midi
  if (
    typeof low !== 'number'
    || typeof high !== 'number'
    || typeof median !== 'number'
    || !Number.isFinite(low)
    || !Number.isFinite(high)
    || !Number.isFinite(median)
  ) {
    return null
  }
  return {
    lowMidi: Math.min(low, high),
    highMidi: Math.max(low, high),
    medianMidi: median,
  }
}

export interface TrackPitchFitAnalysis {
  band: PitchComfortBand
  notesLow: number
  notesHigh: number
  notesMedian: number
  shiftedLow: number
  shiftedHigh: number
  shiftedMedian: number
  outOfRangeCount: number
  totalNotes: number
  recommendedShift: number
  status: 'good' | 'high' | 'low' | 'wide'
}

export function analyzeTrackPitchFit(
  notes: readonly Note[],
  voice?: VoiceProfile | null,
  pitchShift = 0,
): TrackPitchFitAnalysis | null {
  const band = pitchComfortBand(voice)
  if (!band || !notes.length) return null

  const sorted = notes.map(n => Number(n.pitch)).filter(Number.isFinite).sort((a, b) => a - b)
  if (!sorted.length) return null

  const mid = Math.floor(sorted.length / 2)
  const notesMedian = sorted.length % 2 === 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2
  const notesLow = sorted[0]
  const notesHigh = sorted[sorted.length - 1]
  const shift = Math.max(-12, Math.min(12, Math.round(Number(pitchShift) || 0)))

  let outOfRangeCount = 0
  let belowCount = 0
  let aboveCount = 0
  for (const rawPitch of sorted) {
    const eff = rawPitch + shift
    if (eff < band.lowMidi - 1) {
      outOfRangeCount += 1
      belowCount += 1
    } else if (eff > band.highMidi + 1) {
      outOfRangeCount += 1
      aboveCount += 1
    }
  }

  const shiftedLow = notesLow + shift
  const shiftedHigh = notesHigh + shift
  const shiftedMedian = notesMedian + shift
  const recommendedShift = Math.max(-12, Math.min(12, Math.round(band.medianMidi - notesMedian)))

  let status: TrackPitchFitAnalysis['status'] = 'good'
  if (aboveCount > 0 && belowCount > 0) status = 'wide'
  else if (aboveCount > 0 || shiftedMedian > band.highMidi + 0.5) status = 'high'
  else if (belowCount > 0 || shiftedMedian < band.lowMidi - 0.5) status = 'low'

  return {
    band,
    notesLow,
    notesHigh,
    notesMedian,
    shiftedLow,
    shiftedHigh,
    shiftedMedian,
    outOfRangeCount,
    totalNotes: sorted.length,
    recommendedShift,
    status,
  }
}

export function resolveEffectiveControlMode(track?: Track | null): {
  configured: 'auto' | 'score' | 'melody'
  effective: 'score' | 'melody'
  reason: 'explicit' | 'pitch_edits' | 'default'
} {
  const configured = track?.vocal_control_mode || 'auto'
  if (configured === 'score' || configured === 'melody') {
    return { configured, effective: configured, reason: 'explicit' }
  }
  if (!track) return { configured: 'auto', effective: 'score', reason: 'default' }

  const disabledClips = new Set((track.vocal_clips || []).filter(clip => clip.disabled).map(clip => clip.id))
  const activeNotes = (track.notes || []).filter(note => !note.clip_id || !disabledClips.has(note.clip_id))
  const byTick = new Map<number, { value?: number; voiced?: boolean | null; absolute_pitch?: number | null }>()
  const unkeyedPoints: { value?: number; voiced?: boolean | null; absolute_pitch?: number | null }[] = []
  for (const point of track.automation?.pitch_cents || []) {
    const tick = Number(point.ticks)
    if (Number.isFinite(tick)) byTick.set(Math.trunc(tick), point)
    else unkeyedPoints.push(point)
  }
  const sortedClips = [...(track.vocal_clips || [])].sort(
    (a, b) => Number(a.start_ticks) - Number(b.start_ticks) || String(a.id).localeCompare(String(b.id)),
  )
  for (const clip of sortedClips) {
    if (clip.disabled) continue
    const clipStart = Number(clip.start_ticks)
    const clipEnd = clipStart + Number(clip.duration_ticks)
    for (const point of clip.automation?.pitch_cents || []) {
      const tick = Number(point.ticks)
      if (Number.isFinite(tick) && tick >= clipStart && tick <= clipEnd) {
        byTick.set(Math.trunc(tick), point)
      }
    }
  }
  const pitchPoints = [...byTick.values(), ...unkeyedPoints]

  const hasCurveEdits = pitchPoints.some(
    point => Math.abs(Number(point.value || 0)) > 1e-6 || point.voiced === false || point.absolute_pitch != null,
  )
  if (hasCurveEdits) return { configured: 'auto', effective: 'melody', reason: 'pitch_edits' }

  const hasNotePitchEdits = activeNotes.some(
    note => (note.pitch_curve?.length || 0) > 0 || note.vibrato != null,
  )
  if (hasNotePitchEdits) return { configured: 'auto', effective: 'melody', reason: 'pitch_edits' }

  return { configured: 'auto', effective: 'score', reason: 'default' }
}

export function validateFlashForm(input: {
  caption: string
  lyrics?: string
  duration?: number | null
}): string {
  const caption = (input.caption || '').trim()
  if (!caption) return 'Enter a style caption before generating with ACE Music Flash'
  const lyrics = (input.lyrics || '').trim()
  if (caption.length + lyrics.length > MAX_FLASH_PROMPT_CHARS) {
    return 'Caption and lyrics together cannot exceed 4096 characters'
  }
  if (input.duration !== undefined && input.duration !== null) {
    if (typeof input.duration !== 'number' || !Number.isFinite(input.duration) || input.duration < 0.08 || input.duration > 600) {
      return 'Duration override must be between 0.08 and 600 seconds'
    }
  }
  return ''
}

export function decodeFlashPcmF32Stereo(buffer: ArrayBuffer): {
  left: Float32Array
  right: Float32Array
  frames: number
} {
  const frames = Math.floor(buffer.byteLength / 8)
  const left = new Float32Array(frames)
  const right = new Float32Array(frames)
  const view = new DataView(buffer)
  const clampSample = (value: number) => (Number.isFinite(value) ? Math.max(-1, Math.min(1, value)) : 0)
  for (let i = 0; i < frames; i += 1) {
    const offset = i * 8
    left[i] = clampSample(view.getFloat32(offset, true))
    right[i] = clampSample(view.getFloat32(offset + 4, true))
  }
  return { left, right, frames }
}

export type FlashSessionLifecycleStatus =
  | 'idle'
  | 'queued'
  | 'running'
  | 'paused'
  | 'complete'
  | 'stopped'
  | 'failed'

export function shouldPollFlashStatus(status: string): boolean {
  return status === 'queued' || status === 'running' || status === 'paused'
}

export function extractFlashSessionId(
  payload: Record<string, any> | null | undefined,
  fallback = '',
): string {
  const candidates = [
    payload?.id,
    payload?.session_id,
    payload?.session?.id,
    payload?.session?.session_id,
  ]
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim()) {
      return candidate.trim()
    }
  }
  return fallback
}

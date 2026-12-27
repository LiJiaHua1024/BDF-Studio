import { tr } from './i18n'
import { safeStorageGet, safeStorageSet } from './safeStorage'

export const SCALE_INTERVALS: Record<string, number[]> = {
  major: [0, 2, 4, 5, 7, 9, 11],
  minor: [0, 2, 3, 5, 7, 8, 10],
  harmonic_minor: [0, 2, 3, 5, 7, 8, 11],
  melodic_minor: [0, 2, 3, 5, 7, 9, 11],
  major_pentatonic: [0, 2, 4, 7, 9],
  minor_pentatonic: [0, 3, 5, 7, 10],
  blues: [0, 3, 5, 6, 7, 10],
  dorian: [0, 2, 3, 5, 7, 9, 10],
  phrygian: [0, 1, 3, 5, 7, 8, 10],
  lydian: [0, 2, 4, 6, 7, 9, 11],
  mixolydian: [0, 2, 4, 5, 7, 9, 10],
  locrian: [0, 1, 3, 5, 6, 8, 10],
}

export const SCALE_TYPES = [
  ['major', 'Major'],
  ['minor', 'Natural minor'],
  ['harmonic_minor', 'Harmonic minor'],
  ['melodic_minor', 'Melodic minor (ascending)'],
  ['major_pentatonic', 'Major pentatonic'],
  ['minor_pentatonic', 'Minor pentatonic'],
  ['blues', 'Minor blues'],
  ['dorian', 'Dorian'],
  ['phrygian', 'Phrygian'],
  ['lydian', 'Lydian'],
  ['mixolydian', 'Mixolydian'],
  ['locrian', 'Locrian'],
] as const

export function scaleTypeLabel(scaleType: string): string {
  return tr(SCALE_TYPES.find(([id]) => id === scaleType)?.[1] || SCALE_TYPES[0][1])
}

export function validScaleType(scaleType: string | null): string {
  return scaleType && SCALE_INTERVALS[scaleType] ? scaleType : 'major'
}

export function normalizeStoredScaleRoot(): number {
  const raw = safeStorageGet('bdf_studio_scale_root')
  if (raw === null) return 0
  const trimmed = raw.trim()
  if (/^\d+$/.test(trimmed)) {
    const parsed = Number(trimmed)
    if (Number.isInteger(parsed) && parsed >= 0 && parsed <= 11) {
      if (trimmed !== raw) safeStorageSet('bdf_studio_scale_root', String(parsed))
      return parsed
    }
  }
  safeStorageSet('bdf_studio_scale_root', '0')
  return 0
}

export const SCALE_ROOT_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
export const FLAT_ROOT_NAMES = ['C', 'Db', 'D', 'Eb', 'E', 'F', 'Gb', 'G', 'Ab', 'A', 'Bb', 'B']

export interface KeySignature {
  root: number
  scale: string
}

// Major flat keys: F (5), Bb (10), Eb (3), Ab (8), Db (1), Gb (6)
// Minor/other flat keys: D (2), G (7), C (0), F (5), Bb (10), Eb (3)
const MAJOR_FLAT_ROOTS = new Set([5, 10, 3, 8, 1, 6])
const MINOR_FLAT_ROOTS = new Set([2, 7, 0, 5, 10, 3])

export function usesFlatSpelling(root: number, scaleType: string): boolean {
  const norm = ((Math.round(root) % 12) + 12) % 12
  const lower = (scaleType || 'major').toLowerCase()
  if (lower.includes('minor') || lower === 'dorian' || lower === 'phrygian' || lower === 'locrian' || lower === 'blues') {
    return MINOR_FLAT_ROOTS.has(norm)
  }
  return MAJOR_FLAT_ROOTS.has(norm)
}

export function rootNamesForKey(root: number, scaleType = 'major'): string[] {
  return usesFlatSpelling(root, scaleType) ? FLAT_ROOT_NAMES : SCALE_ROOT_NAMES
}

export function pitchClassName(pitchClass: number, keyRoot?: number, keyScale = 'major'): string {
  const pc = ((Math.round(pitchClass) % 12) + 12) % 12
  const names = keyRoot !== undefined ? rootNamesForKey(keyRoot, keyScale) : SCALE_ROOT_NAMES
  return names[pc]
}

export function midiNoteName(pitch: number, keyRoot?: number, keyScale = 'major'): string {
  const rounded = Math.round(pitch)
  const octave = Math.floor(rounded / 12) - 1
  return `${pitchClassName(rounded, keyRoot, keyScale)}${octave}`
}

export function projectKeySignature(project: { metadata?: Record<string, any>; chord_track?: { clips?: Array<{ chords?: Array<{ root: number; quality: string }> }> } } | null | undefined): KeySignature {
  const raw = project?.metadata?.key_signature
  if (raw && typeof raw === 'object') {
    const r = Number((raw as { root?: unknown }).root)
    const s = typeof (raw as { scale?: unknown }).scale === 'string' ? validScaleType((raw as { scale?: string }).scale || null) : 'major'
    if (Number.isInteger(r) && r >= 0 && r <= 11) {
      return { root: r, scale: s }
    }
  }
  const firstChord = project?.chord_track?.clips?.[0]?.chords?.[0]
  if (firstChord && Number.isInteger(firstChord.root) && firstChord.root >= 0 && firstChord.root <= 11) {
    const isMinor = String(firstChord.quality || '').startsWith('minor') || firstChord.quality === 'diminished'
    return { root: firstChord.root, scale: isMinor ? 'minor' : 'major' }
  }
  return { root: normalizeStoredScaleRoot(), scale: validScaleType(safeStorageGet('bdf_studio_scale_type')) }
}

export function setProjectKeySignature(project: { metadata?: Record<string, any> }, root: number, scale: string): void {
  if (!project.metadata || typeof project.metadata !== 'object') {
    project.metadata = {}
  }
  const normRoot = ((Math.round(root) % 12) + 12) % 12
  const normScale = validScaleType(scale)
  project.metadata.key_signature = { root: normRoot, scale: normScale }
  safeStorageSet('bdf_studio_scale_root', String(normRoot))
  safeStorageSet('bdf_studio_scale_type', normScale)
}

export function scalePitchClasses(root: number, scaleType: string): number[] {
  const intervals = SCALE_INTERVALS[scaleType] || SCALE_INTERVALS.major
  return Array.from(new Set(intervals.map(interval => (root + interval) % 12))).sort((a, b) => a - b)
}

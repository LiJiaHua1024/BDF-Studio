import { tr } from './i18n'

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
  try {
    if (typeof window === 'undefined' || !window.localStorage) return 0
    const raw = window.localStorage.getItem('bdf_studio_scale_root')
    if (raw === null) return 0
    const trimmed = raw.trim()
    if (/^\d+$/.test(trimmed)) {
      const parsed = Number(trimmed)
      if (Number.isInteger(parsed) && parsed >= 0 && parsed <= 11) {
        if (trimmed !== raw) window.localStorage.setItem('bdf_studio_scale_root', String(parsed))
        return parsed
      }
    }
    window.localStorage.setItem('bdf_studio_scale_root', '0')
    return 0
  } catch {
    return 0
  }
}

export const SCALE_ROOT_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']

export function scalePitchClasses(root: number, scaleType: string): number[] {
  const intervals = SCALE_INTERVALS[scaleType] || SCALE_INTERVALS.major
  return Array.from(new Set(intervals.map(interval => (root + interval) % 12))).sort((a, b) => a - b)
}

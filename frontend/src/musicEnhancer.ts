import type { Project, RenderJob } from './types'

export const ENHANCER_MAX_SELECTION_SECONDS = 600

export interface EnhancerFormInput {
  caption: string
  lyrics: string
  consistency: number
  keyOverride: string
  selectionStart: number
  selectionEnd: number
}

export interface EnhancerVersion {
  job: RenderJob
  committed: boolean
}

export function enhancerSelectionValid(start: number, end: number): boolean {
  const seconds = end - start
  return Number.isFinite(start) && Number.isFinite(end) && start >= 0 && seconds > 0 && seconds <= ENHANCER_MAX_SELECTION_SECONDS
}

export function validateKeyOverrideText(value: string): string {
  const text = value.trim().replace(/\s+/g, ' ')
  if (!text) return ''
  const parts = text.split(' ')
  if (parts.length !== 2) return 'Key override must look like C major or F# minor.'
  const [note, mode] = parts
  if (!/^[A-Ga-g](#|b|♯|♭)?$/.test(note)) return 'Key override must use a note A–G with optional #/b accidental.'
  if (!/^(major|minor)$/i.test(mode)) return 'Key override mode must be major or minor.'
  return ''
}

export function validateEnhancerForm(input: EnhancerFormInput): string {
  if (!enhancerSelectionValid(input.selectionStart, input.selectionEnd)) return 'Create an arrangement time selection before enhancing.'
  if (!input.caption.trim()) return 'Enter a target style for the enhancement.'
  if (input.lyrics.length > 4096) return 'Lyrics must be at most 4096 characters.'
  if (!Number.isFinite(input.consistency) || input.consistency < 0 || input.consistency > 1) return 'Consistency must be between 0 and 1.'
  return validateKeyOverrideText(input.keyOverride)
}

export function enhancerVersions(jobs: RenderJob[], project: Project): EnhancerVersion[] {
  return jobs
    .filter(job => job.project_id === project.id && job.mode === 'music_enhance')
    .sort((a, b) => (b.created_at || 0) - (a.created_at || 0))
    .map(job => ({
      job,
      committed: project.tracks.some(track => (track.clips || []).some(clip => clip.created_by_job_id === job.id)),
    }))
}

export function formatEnhancerSeconds(seconds: number): string {
  const text = seconds.toFixed(4).replace(/(\.\d*?[1-9])0+$/, '$1').replace(/\.0+$/, '.00')
  return `${text}s`
}

export function enhancerKeyLabel(job: RenderJob): string {
  if (!job.enhance_key) return ''
  return job.enhance_key
}

export const ENHANCER_STYLE_PRESETS: { key: string; caption: string }[] = [
  { key: 'Preset polished pop', caption: 'polished modern pop production, wide stereo image, controlled low end, glossy vocals' },
  { key: 'Preset warm analog', caption: 'warm analog console character, gentle tape saturation, rounded transients, vintage sheen' },
  { key: 'Preset cinematic orchestral', caption: 'cinematic orchestral expansion, lush strings, deep concert hall space, dramatic dynamics' },
  { key: 'Preset lo-fi', caption: 'lo-fi intimate treatment, soft noise texture, muffled high end, relaxed swing feel' },
]

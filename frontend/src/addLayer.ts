import type { Project, RenderJob } from './types'

export const ADD_LAYER_TYPES = ['backing_vocals', 'drums', 'bass', 'guitar', 'strings', 'synth', 'custom'] as const
export type AddLayerType = typeof ADD_LAYER_TYPES[number]

export interface AddLayerCandidateGroup {
  groupId: string
  createdAt: number
  jobs: RenderJob[]
}

export const ADD_LAYER_MAX_CONTEXT_SECONDS = 600

export interface AddLayerFormInput {
  layerType: AddLayerType
  customInstrument: string
  caption: string
  lyrics: string
  selectionStart: number
  selectionEnd: number
  useFullProjectContext?: boolean
}

export function layerTypeLabelKey(layerType: string): string {
  const normalized = layerType.trim().toLowerCase()
  if (normalized === 'backing_vocals') return 'Layer type Backing Vocals'
  if (normalized === 'drums') return 'Layer type Drums'
  if (normalized === 'bass') return 'Layer type Bass'
  if (normalized === 'guitar') return 'Layer type Guitar'
  if (normalized === 'strings') return 'Layer type Strings'
  if (normalized === 'synth') return 'Layer type Synth'
  return 'Layer type Custom'
}

export function groupAddLayerCandidates(jobs: RenderJob[], projectId: string): AddLayerCandidateGroup[] {
  const groups = new Map<string, RenderJob[]>()
  for (const job of jobs) {
    if (job.project_id !== projectId || job.mode !== 'add_layer') continue
    const groupId = job.candidate_group_id || `ungrouped-${job.id}`
    const existing = groups.get(groupId) || []
    existing.push(job)
    groups.set(groupId, existing)
  }
  return Array.from(groups.entries())
    .map(([groupId, groupJobs]) => ({
      groupId,
      createdAt: Math.max(...groupJobs.map(job => job.created_at || 0)),
      jobs: [...groupJobs].sort((a, b) => (a.candidate_index || 0) - (b.candidate_index || 0) || a.created_at - b.created_at),
    }))
    .sort((a, b) => b.createdAt - a.createdAt)
}

export function addLayerCandidateCommitted(job: RenderJob, project: Project): boolean {
  return project.tracks.some(track => (track.clips || []).some(clip => clip.created_by_job_id === job.id))
}


export function formatAddLayerSeconds(seconds: number): string {
  const text = seconds.toFixed(4).replace(/(\.\d*?[1-9])0+$/, '$1').replace(/\.0+$/, '.00')
  return `${text}s`
}

export function addLayerSelectionValid(start: number, end: number, useFullProjectContext = true): boolean {
  const seconds = end - start
  return (
    Number.isFinite(start)
    && Number.isFinite(end)
    && start >= 0
    && seconds >= 1
    && seconds <= 120
    && (!useFullProjectContext || end <= ADD_LAYER_MAX_CONTEXT_SECONDS)
  )
}

export function validateAddLayerForm(input: AddLayerFormInput): string {
  if (!addLayerSelectionValid(input.selectionStart, input.selectionEnd, input.useFullProjectContext ?? true)) return 'Create an arrangement time selection of 1–120 seconds before generating a layer.'
  const caption = input.caption.trim()
  if (!caption) return 'Enter a short style description for the layer.'
  if (caption.length > 512) return 'Style description must be at most 512 characters.'
  const custom = input.customInstrument.trim().replace(/\s+/g, ' ')
  if (input.layerType === 'custom') {
    if (/[\x00-\x1f\x7f-\x9f]/.test(input.customInstrument)) return 'Custom instrument text must not contain control characters.'
    if (!custom) return 'Enter the custom instrument or sound to generate.'
    if (custom.length > 120) return 'Custom instrument text must be at most 120 characters.'
    if (`${custom}, ${caption}`.length > 512) return 'The combined custom instrument and style description must be at most 512 characters.'
  }
  if (input.layerType === 'backing_vocals' && input.lyrics.length > 4096) return 'Backing reference lyrics must be at most 4096 characters.'
  return ''
}

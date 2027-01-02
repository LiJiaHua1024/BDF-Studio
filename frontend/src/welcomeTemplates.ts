import type { BuiltinProjectTemplate, Project } from './types'

export const FIRST_RUN_WELCOME_DISMISSED_KEY = 'bdf_studio_first_run_template_welcome_dismissed'

function arrayHasItems(value: unknown): boolean {
  return Array.isArray(value) && value.length > 0
}

function automationHasPoints(automation: unknown): boolean {
  if (!automation || typeof automation !== 'object') return false
  return Object.values(automation as Record<string, unknown>).some(arrayHasItems)
}

// Default blank titles, plus the auto-numbered variants ("未命名 BDF Studio 工程 2") created
// when a second blank project is requested while one already exists.
const BLANK_STARTER_TITLE_RE = /^(?:Untitled BDF Studio Project|未命名 BDF Studio 工程)(?: (?:[2-9]|[1-9][0-9]+))?$/

function isBlankStarterTitle(title: string | undefined | null): boolean {
  return BLANK_STARTER_TITLE_RE.test(String(title ?? '').trim())
}

function isDefaultTempoAndMeter(project: Project): boolean {
  if (typeof project.bpm === 'number' && Math.abs(project.bpm - 120) > 1e-6) return false
  if (project.time_signature) {
    if (project.time_signature.numerator !== 4 || project.time_signature.denominator !== 4) return false
  }
  if (arrayHasItems(project.signature_map)) return false
  if (Array.isArray(project.tempo_map) && project.tempo_map.length > 0) {
    if (project.tempo_map.length > 1) return false
    const point = project.tempo_map[0]
    if (
      (point.ticks ?? 0) !== 0
      || Math.abs((point.bpm ?? 120) - 120) > 1e-6
      || (point.curve && point.curve !== 'step')
      || point.curve_mid_bpm != null
    ) {
      return false
    }
  }
  return true
}

export function isBlankDefaultProject(project: Project | null | undefined): boolean {
  if (!project || !isBlankStarterTitle(project.title)) return false
  if (
    arrayHasItems(project.chord_track?.clips)
    || project.video_track?.clip
    || arrayHasItems(project.master_effects)
    || arrayHasItems(project.buses)
    || !isDefaultTempoAndMeter(project)
  ) {
    return false
  }
  if (!Array.isArray(project.tracks) || project.tracks.length !== 1) return false
  const track = project.tracks[0]
  if (!track || track.type !== 'vocal') return false
  return !arrayHasItems(track.notes)
    && !arrayHasItems(track.clips)
    && !arrayHasItems(track.midi_clips)
    && !arrayHasItems(track.vocal_clips)
    && !arrayHasItems(track.breaths)
    && !arrayHasItems(track.effects)
    && !arrayHasItems(track.unison_voices)
    && !track.render_path
    && !track.reference_voice_path
    && !automationHasPoints(track.automation)
}

export function shouldShowFirstRunTemplateWizard(options: {
  workspaceWasEmpty: boolean
  projectCount: number
  project: Project | null | undefined
  dismissed: boolean
  hasCorruptProjects?: boolean
}): boolean {
  if (options.dismissed || options.hasCorruptProjects) return false
  if (options.workspaceWasEmpty) return true
  return options.projectCount <= 1 && isBlankDefaultProject(options.project)
}

export function builtinTemplateName(template: BuiltinProjectTemplate, locale: string): string {
  return locale.toLowerCase().startsWith('zh') ? template.name_zh : template.name
}

export function builtinTemplateDescription(template: BuiltinProjectTemplate, locale: string): string {
  return locale.toLowerCase().startsWith('zh') ? template.description_zh : template.description
}

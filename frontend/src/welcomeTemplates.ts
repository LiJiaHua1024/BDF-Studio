import type { BuiltinProjectTemplate, Project } from './types'

export const FIRST_RUN_WELCOME_DISMISSED_KEY = 'openace_first_run_template_welcome_dismissed'

function arrayHasItems(value: unknown): boolean {
  return Array.isArray(value) && value.length > 0
}

function automationHasPoints(automation: unknown): boolean {
  if (!automation || typeof automation !== 'object') return false
  return Object.values(automation as Record<string, unknown>).some(arrayHasItems)
}

const BLANK_STARTER_TITLES = new Set(['Untitled BDF Studio Project', 'Untitled OpenACE Project'])

export function isBlankDefaultProject(project: Project | null | undefined): boolean {
  if (!project || !BLANK_STARTER_TITLES.has(project.title)) return false
  if (arrayHasItems(project.chord_track?.clips) || project.video_track?.clip || arrayHasItems(project.master_effects)) return false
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
